from rest_framework import permissions


def _payload_region_id(request, view):
    """
    Region of the contract implied by a create payload. Detail actions
    (e.g. boq-import) are scoped by the viewset queryset (404), so the
    URL pk is deliberately not used here. Returns None when nothing in
    the payload identifies a contract — serializer validation decides.
    """
    contract_id = request.data.get('contract')
    boq_item_id = request.data.get('boq_item')
    if boq_item_id is not None:
        from .models import BOQItem
        try:
            return BOQItem.objects.get(pk=boq_item_id).contract.project.region_id
        except (BOQItem.DoesNotExist, ValueError, TypeError):
            return None
    if contract_id is not None:
        from .models import Contract
        try:
            return Contract.objects.get(pk=contract_id).project.region_id
        except (Contract.DoesNotExist, ValueError, TypeError):
            return None
    return None


class ContractScopedPermission(permissions.BasePermission):
    """
    Admin          -> full access to everything.
    Regional Mgr   -> full CRUD, but only for contracts (and their
                       variation orders / EoTs / IPCs / claims) whose
                       parent project belongs to their own region.
    Engineer       -> read + create inside their region. Can only
                       edit/delete records that are still PENDING
                       (approved_date null); can never set the
                       approval date themselves.
    National Viewer-> read-only, no exceptions here (unlike projects,
                       contracts have no field they're allowed to edit).
    """

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False

        if user.role == 'admin':
            return True
        if user.role in ('regional_manager', 'engineer'):
            if request.method == 'POST':
                # creates have no object to check yet — resolve the
                # region from the payload's contract/BOQ item instead
                if user.role == 'engineer' and 'approved_date' in request.data:
                    return False
                region_id = _payload_region_id(request, view)
                return region_id is None or region_id == user.region_id
            return True  # narrowed per-object below
        if user.role == 'national_viewer':
            return request.method in permissions.SAFE_METHODS

        return False

    def has_object_permission(self, request, view, obj):
        user = request.user

        if user.role == 'admin':
            return True

        # obj is a Contract, or something with a .contract (VO/EoT/IPC/Claim/BOQSection/BOQItem)
        # or something with a .boq_item (PhysicalProgress/IPCLineItem)
        project_region_id = getattr(obj, 'project', None) and obj.project.region_id
        if project_region_id is None and hasattr(obj, 'contract'):
            project_region_id = obj.contract.project.region_id
        if project_region_id is None and hasattr(obj, 'boq_item'):
            project_region_id = obj.boq_item.contract.project.region_id

        if user.role == 'regional_manager':
            return project_region_id == user.region_id

        if user.role == 'engineer':
            if request.method in permissions.SAFE_METHODS:
                return project_region_id == user.region_id
            # approvals are manager work — never reachable by engineers
            if 'approved_date' in request.data:
                return False
            # writable only while the record is pending; objects with no
            # approval lifecycle (contracts, BOQ rows, claims) are read-only
            return project_region_id == user.region_id and getattr(
                obj, 'approved_date', 'locked') is None

        if user.role == 'national_viewer':
            return request.method in permissions.SAFE_METHODS

        return False