from rest_framework import permissions


class MonitoringScopedPermission(permissions.BasePermission):
   
    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.role in ('admin', 'regional_manager'):
            return True
        if user.role == 'engineer':
            if request.method in permissions.SAFE_METHODS:
                return True
            # field staff report issues and upload documents; everything else is read-only
            if request.method != 'POST':
                return False
            serializer_class = getattr(view, 'serializer_class', None)
            model = getattr(getattr(serializer_class, 'Meta', None), 'model', None)
            if getattr(model, '__name__', '') not in ('Issue', 'Document'):
                return False
            from projects.models import Project
            project = Project.objects.filter(pk=request.data.get('project')).first()
            return project is not None and project.region_id == user.region_id
        if user.role == 'national_viewer':
            return request.method in permissions.SAFE_METHODS
        return False

    def has_object_permission(self, request, view, obj):
        user = request.user
        if user.role == 'admin':
            return True
        if user.role == 'regional_manager':
            return obj.project.region_id == user.region_id
        if user.role == 'engineer':
            return request.method in permissions.SAFE_METHODS and obj.project.region_id == user.region_id
        if user.role == 'national_viewer':
            return request.method in permissions.SAFE_METHODS
        return False


class AlertPermission(permissions.BasePermission):
    """
    Alerts are created/deleted by the scheduled job (admin identity).
    Any authenticated manager can PATCH status (acknowledge / resolve).
    Engineers read only their region's alerts; national_viewer is read-only.
    """

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if request.method in permissions.SAFE_METHODS:
            return True
        if request.method == 'PATCH':
            return user.role in ('admin', 'regional_manager')
        return user.role == 'admin'

    def has_object_permission(self, request, view, obj):
        user = request.user
        if request.method in permissions.SAFE_METHODS:
            if user.role in ('regional_manager', 'engineer'):
                return obj.project.region_id == user.region_id
            return True
        if request.method == 'PATCH':
            if user.role == 'admin':
                return True
            if user.role == 'regional_manager':
                return obj.project.region_id == user.region_id
            return False
        return user.role == 'admin'