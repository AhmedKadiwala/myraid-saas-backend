import uuid
from datetime import timedelta
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.text import slugify
from rest_framework.views import APIView
from rest_framework.permissions import AllowAny,IsAuthenticated
from rest_framework.throttling import AnonRateThrottle
from rest_framework import serializers
from rest_framework.response import Response
from apps.core.models import User,Tenant,TenantMembership,TenantSettings,SubscriptionPlan,Branch,Role,RolePermission,UserRole,BusinessPermission
from apps.core.management.commands.bootstrap_saas import PERMISSIONS as SALES_PERMISSIONS
from apps.core.admin_access import is_platform_owner
from django.db.models import Q
from rest_framework.exceptions import PermissionDenied
from .catalog import FEATURES,PERMISSIONS,price_quote
from .models import ErpSettings,Entitlement
from .otp import normalize_phone


def install_permission_catalog():
    existing_codes = set(BusinessPermission.objects.values_list("code", flat=True))
    to_create = []
    seen = set(existing_codes)
    for group, actions in PERMISSIONS.items():
        for action in actions:
            code = f"{group}.{action}"
            if code not in seen:
                seen.add(code)
                to_create.append(BusinessPermission(code=code, name=code.replace(".", " ").title(), module=group))
    for group, action_codes in SALES_PERMISSIONS.items():
        for code in action_codes:
            if code not in seen:
                seen.add(code)
                to_create.append(BusinessPermission(code=code, name=code.replace(".", " ").title(), module=group))
    if to_create:
        BusinessPermission.objects.bulk_create(to_create, ignore_conflicts=True)
    return list(BusinessPermission.objects.filter(is_active=True))


def install_predefined_roles(tenant):
    from .catalog import PREDEFINED_ROLE_TEMPLATES
    all_perms = {p.code: p for p in install_permission_catalog()}
    created_roles = []
    for code, (name, perm_spec) in PREDEFINED_ROLE_TEMPLATES.items():
        role, _ = Role.objects.get_or_create(
            tenant=tenant,
            code=code,
            defaults={"name": name, "is_system": True, "approved_for_tenant_assignment": True},
        )
        wanted = list(all_perms.values()) if perm_spec == "__ALL__" else [all_perms[c] for c in perm_spec if c in all_perms]
        existing_ids = set(role.permission_links.values_list("permission_id", flat=True))
        links = [RolePermission(role=role, permission=p) for p in wanted if p.id not in existing_ids]
        if links:
            RolePermission.objects.bulk_create(links, ignore_conflicts=True)
        created_roles.append(role)
    return created_roles


def owner_role(tenant, user):
    install_predefined_roles(tenant)
    role, _ = Role.objects.get_or_create(
        tenant=tenant, code="tenant-admin", defaults={"name": "ERP Owner", "is_system": True}
    )
    permissions = install_permission_catalog()
    existing_ids = set(role.permission_links.values_list("permission_id", flat=True))
    new_links = [
        RolePermission(role=role, permission=p)
        for p in permissions
        if p.id not in existing_ids
    ]
    if new_links:
        RolePermission.objects.bulk_create(new_links, ignore_conflicts=True)
    UserRole.objects.filter(tenant=tenant, user=user, is_active=True).exclude(role=role).update(is_active=False)
    assignment, _ = UserRole.objects.get_or_create(
        tenant=tenant, user=user, role=role, branch=None, defaults={"assigned_by": user}
    )
    if not assignment.is_active:
        assignment.is_active = True
        assignment.save(update_fields=["is_active", "updated_at"])


def create_company_workspace(user,company_name,selected):
    price_quote(selected)  # Validate feature names/dependencies; public pricing is negotiated.
    selected = [key for key in FEATURES if key != "gst_integrations"]
    quote={"pricing_mode":"negotiated","monthly":None,"currency":"INR","trial_days":settings.ERP_TRIAL_DAYS,"features":sorted(set(selected))}
    plan,_=SubscriptionPlan.objects.get_or_create(code="erp-full-trial",defaults={"name":"Full ERP access","price_monthly":0,"user_limit":50,"branch_limit":5,"storage_limit_mb":1024})
    slug=f"{slugify(company_name)[:45] or 'company'}-{uuid.uuid4().hex[:8]}";expiry=timezone.now()+timedelta(days=settings.ERP_TRIAL_DAYS)
    tenant=Tenant.objects.create(name=company_name,owner=user,slug=slug,status="trial",plan=plan,trial_ends_at=expiry)
    branch=Branch.objects.create(tenant=tenant,name="Main branch",code="main")
    TenantMembership.objects.create(tenant=tenant,user=user,is_tenant_admin=True,default_branch=branch)
    TenantSettings.objects.create(tenant=tenant);ErpSettings.objects.create(tenant=tenant,legal_name=company_name);owner_role(tenant,user)
    for feature in set(selected):Entitlement.objects.create(tenant=tenant,feature=feature,enabled=True,expires_at=expiry,reason="All-module seven-day trial",changed_by=user)
    return tenant,expiry,quote


class OnboardInput(serializers.Serializer):
    company_name=serializers.CharField(max_length=200);name=serializers.CharField(max_length=150);username=serializers.CharField(max_length=40,required=False,allow_blank=True);password=serializers.CharField(min_length=8,required=False,allow_blank=True,write_only=True);email=serializers.EmailField(required=False,allow_blank=True);phone=serializers.CharField(max_length=16,required=False,allow_blank=True);features=serializers.ListField(child=serializers.CharField(),default=list)
    def validate(self,data):
        phone=data.get("phone","").strip()
        if phone:
            phone=normalize_phone(phone);digits=phone[-10:]
            if User.objects.filter(phone_e164=phone).exists() or User.objects.filter(phone=digits).exists():raise serializers.ValidationError({"phone":"That phone number already belongs to an account."})
            data["phone"]=phone
        username=str(data.get("username") or "").strip().lower()
        if not username:
            base=slugify(data.get("name","")) or (phone.replace("+","") if phone else "owner")
            cand=(base[:30] or "owner").lower()
            if len(cand)<3:cand=f"user_{cand}"
            base_cand=cand;suf=1
            while User.objects.filter(username__iexact=cand).exists():
                cand=f"{base_cand}_{suf}";suf+=1
            data["username"]=cand
        else:
            if not all(c.isalnum() or c in "_.-" for c in username) or len(username)<3 or len(username)>40:
                raise serializers.ValidationError({"username":"Choose a username using 3–40 letters, numbers, dots, dashes or underscores."})
            if User.objects.filter(username__iexact=username).exists():raise serializers.ValidationError({"username":"That username is already taken."})
            data["username"]=username
        if not data.get("password"):
            import secrets
            data["password"]=secrets.token_urlsafe(16)
        email=data.get("email","").strip().lower()
        if email and User.objects.filter(email__iexact=email).exists():raise serializers.ValidationError({"email":"That email already has an account. Sign in instead."})
        data["email"]=email
        price_quote(data["features"]);return data


class SignupThrottle(AnonRateThrottle):rate="5/hour"
class OnboardView(APIView):
    authentication_classes=[];permission_classes=[AllowAny];throttle_classes=[SignupThrottle]
    @transaction.atomic
    def post(self,request):
        serializer=OnboardInput(data=request.data);serializer.is_valid(raise_exception=True);data=serializer.validated_data
        first,_,last=data["name"].partition(" ")
        email=data["email"] or f"{data['username'].lower()}.{uuid.uuid4().hex[:10]}@account.myraid.invalid"
        user=User.objects.create_user(email=email,username=data["username"],phone=data.get("phone") or None,password=data["password"],first_name=first,last_name=last,department="admin")
        _,expiry,_=create_company_workspace(user,data["company_name"],data["features"])
        return Response({"message":"Your workspace is ready. Sign in with your username and password.","username":user.username,"trial_ends_at":expiry,"trial_days":settings.ERP_TRIAL_DAYS,"pricing_mode":"negotiated"},status=201)


class AddCompanyView(APIView):
    permission_classes=[IsAuthenticated]
    @transaction.atomic
    def post(self,request):
        if not is_platform_owner(request.user):
            raise PermissionDenied("Only the super admin can add companies to an owner account.")
        phone=normalize_phone(request.data.get("phone"))
        user=User.objects.filter(Q(phone_e164=phone)|Q(phone=phone[-10:]),is_active=True).first()
        if not user:raise serializers.ValidationError({"phone":"Choose an existing active owner phone number."})
        name=str(request.data.get("company_name","")).strip();selected=request.data.get("features",[])
        if not name or len(name)>200:raise serializers.ValidationError({"company_name":"Enter a company name of up to 200 characters."})
        tenant,expiry,quote=create_company_workspace(user,name,selected)
        return Response({"message":"Company workspace created.","tenant_id":tenant.pk,"tenant_name":tenant.name,"trial_ends_at":expiry,"subscription_quote":quote},status=201)
