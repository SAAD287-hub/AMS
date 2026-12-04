# pyright: reportAttributeAccessIssue=false
from django.db import transaction
from rest_framework import viewsets, permissions, filters, status
from rest_framework.decorators import action
from rest_framework.response import Response
from ..models.location_model import Location, LocationTag, LocationType
from ..serializers.location_serializer import LocationListSerializer, LocationSerializer, LocationTagSerializer
from ..permissions import LocationPermission, _has_perm
from ..services.deletion_policy import (
    DeletionBlocked,
    delete_with_policy,
    location_blocker_annotations,
)
from user_management.models import UserProfile


def _is_truthy(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (list, tuple)):
        value = value[0] if value else False
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _with_location_serializer_relations(queryset):
    return queryset.select_related(
        'parent_location',
        'created_by',
        'auto_created_store',
    ).prefetch_related('tags').annotate(
        # Resolve can_delete / delete_blockers inside this query. A location is
        # checked across ~14 relations, and again for its auto-created store,
        # so without this a page costs that many EXISTS per row.
        **location_blocker_annotations()
    )


class LocationTagViewSet(viewsets.ModelViewSet):
    serializer_class = LocationTagSerializer
    permission_classes = [permissions.IsAuthenticated, LocationPermission]
    filter_backends = [filters.SearchFilter]
    search_fields = ['name', 'code', 'category']

    def get_queryset(self):
        return LocationTag.objects.all()


class LocationViewSet(viewsets.ModelViewSet):
    """
    ViewSet for Locations.
    Optimized with select_related for parent relationships.
    """
    serializer_class = LocationSerializer
    permission_classes = [permissions.IsAuthenticated, LocationPermission]
    filter_backends = [filters.SearchFilter]
    search_fields = ['name', 'code']

    def get_serializer_class(self):
        if self.action in {'list', 'assignable', 'transferrable', 'allocatable_targets'}:
            return LocationListSerializer
        if self.request.method == 'GET' and self.action in {'standalone', 'children'}:
            return LocationListSerializer
        return super().get_serializer_class()

    def get_queryset(self):
        # Add select_related to avoid N+1 on parent_location
        queryset = _with_location_serializer_relations(Location.objects.all())
        
        user = self.request.user
        if user.is_superuser:
            return queryset
        
        try:
            profile = user.profile
            scoped_locations = profile.get_location_view_locations()
            return queryset.filter(id__in=scoped_locations.values_list('id', flat=True))
        except (AttributeError, UserProfile.DoesNotExist):
            return Location.objects.none()

    def get_serializer_context(self):
        context = super().get_serializer_context()
        roots = Location.objects.filter(parent_location__isnull=True).select_related('auto_created_store')
        roots = list(roots)
        context['root_locations_by_code'] = {root.code: root for root in roots}
        context['root_locations_by_id'] = {root.pk: root for root in roots}
        # Lets the serializer resolve a row's root in memory. Needed because
        # hierarchy_path does not always start at a true root, so the code
        # lookup above misses and would otherwise walk parent_location row by
        # row through the database.
        context['location_parent_ids'] = dict(
            Location.objects.values_list('pk', 'parent_location_id')
        )
        return context

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        # ?cascade=true takes the sub-tree, its stock records and its empty
        # stock registers with the location. Mirrors the categories endpoint.
        # Anything with transactional history is PROTECT in the schema and
        # still blocks, so this cannot delete an audit trail.
        cascade = str(request.query_params.get('cascade', '')).lower() in ('1', 'true', 'yes')
        try:
            delete_with_policy(instance, cascade_locations=cascade)
        except DeletionBlocked as exc:
            return Response(
                {'detail': 'Delete is blocked by existing dependencies.', 'delete_blockers': exc.blockers},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=['get', 'post'])
    def standalone(self, request):
        """
        GET: list organizational top-level locations for the main Locations page.
        Only University / Department / Building / Other types are returned here;
        physical spaces (Lab, Room, Office, AV Hall, Auditorium, Junkyard) only
        appear when drilling into their parent department.
        POST: create a root location if none exists, otherwise create a standalone
        child under the root. Client-supplied parent/is_standalone flags are ignored.
        """
        ORG_TYPES = {
            LocationType.UNIVERSITY,
            LocationType.DEPARTMENT,
            LocationType.BUILDING,
            LocationType.OTHER,
        }
        if request.method == 'GET':
            queryset = self.filter_queryset(
                self.get_queryset()
                    .filter(is_standalone=True, is_store=False)
                    .filter(location_type__in=ORG_TYPES)
            )
            serializer = self.get_serializer(queryset, many=True)
            return Response(serializer.data)

        root = Location.objects.filter(parent_location__isnull=True).order_by('id').first()
        data = request.data.copy()
        data['parent_location'] = root.id if root else None
        data['is_standalone'] = True
        data['is_store'] = False
        data['is_main_store'] = False

        serializer = self.get_serializer(data=data)
        # The parent is the root, picked here rather than by the client.
        serializer.context['parent_chosen_by_server'] = True
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    @action(detail=True, methods=['get', 'post'])
    def children(self, request, pk=None):
        """
        GET: list immediate children for a standalone/root location. The root view
        excludes standalone children because those are managed as their own units.
        POST: create a non-standalone immediate child under this location.
        """
        parent = self.get_object()

        if request.method == 'GET':
            queryset = self.get_queryset().filter(parent_location=parent)
            if parent.hierarchy_level == 0:
                queryset = queryset.filter(is_standalone=False)
            serializer = self.get_serializer(queryset, many=True)
            return Response(serializer.data)

        if not parent.is_standalone:
            return Response(
                {'detail': 'Sub-locations can only be created under standalone locations.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        data = request.data.copy()
        data['parent_location'] = parent.id
        data['is_standalone'] = False
        create_main_store = _is_truthy(data.get('create_main_store', False))

        if create_main_store:
            if parent.auto_created_store_id or parent.get_main_store():
                return Response(
                    {'detail': 'This location already has a main store.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            data['location_type'] = LocationType.STORE
            data['is_store'] = True
            data['is_main_store'] = True
            data['is_auto_created'] = True
            if not data.get('code'):
                data['code'] = 'CENTRAL-STORE' if parent.parent_location_id is None else f'{parent.code}-MAIN-STORE'

        serializer = self.get_serializer(data=data)
        # The parent came through get_object(), so it is already in scope, and
        # this is the one path allowed to mark a new main store.
        serializer.context['parent_chosen_by_server'] = True
        serializer.context['allow_main_store_flags'] = create_main_store
        serializer.is_valid(raise_exception=True)

        if create_main_store:
            with transaction.atomic():
                self.perform_create(serializer)
                parent.auto_created_store = serializer.instance
                parent.save(update_fields=['auto_created_store'])
        else:
            self.perform_create(serializer)

        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    def _scoped_source(self, user, location_id):
        """Resolve a source store id inside the caller's scope, or None.

        Audit M-2: these lookups used an unscoped get(), so any department's
        store id returned that department's stores, rooms and employees. The
        scope is the Locations view plus the stock-entry scope, so every store
        the stock-entry form can offer as a source still resolves.
        """
        try:
            location_id = int(location_id)
        except (TypeError, ValueError):
            return None
        queryset = Location.objects.select_related('parent_location')
        if not user.is_superuser:
            try:
                profile = user.profile
            except UserProfile.DoesNotExist:
                return None
            scope_ids = set(profile.get_location_view_locations().values_list('id', flat=True))
            scope_ids.update(profile.get_stock_entry_scope_locations().values_list('id', flat=True))
            if location_id not in scope_ids:
                return None
        return queryset.filter(pk=location_id).first()

    @action(detail=False, methods=['get'])
    def transferrable(self, request):
        """
        Returns locations where the user is allowed to transfer from a given source.
        Query Param: from_location_id
        """
        from_loc_id = request.query_params.get('from_location_id')
        if not from_loc_id:
            return Response({"detail": "from_location_id is required"}, status=400)
            
        from_loc = self._scoped_source(request.user, from_loc_id)
        if from_loc is None:
            return Response({"detail": "Source location not found"}, status=404)

        profile = request.user.profile
        queryset = profile.get_transferrable_locations(from_loc)
        
        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def allocatable_targets(self, request):
        """
        Returns locations (rooms) and persons allowed for allocation from a source store.
        Query Param: source_store_id
        """
        source_id = request.query_params.get('source_store_id')
        if not source_id:
            return Response({"detail": "source_store_id is required"}, status=400)
            
        # The response lists employees, so it needs the employee read
        # permission, the same gate as /persons/ (audit M-2).
        user = request.user
        if not (user.is_superuser or _has_perm(user, 'inventory.view_employees') or _has_perm(user, 'inventory.view_person')):
            return Response({"detail": "You do not have permission to view employees."}, status=403)

        source_store = self._scoped_source(user, source_id)
        if source_store is None:
            return Response({"detail": "Source store not found"}, status=404)

        profile = user.profile
        targets = profile.get_allocatable_targets(source_store)

        loc_serializer = self.get_serializer(_with_location_serializer_relations(targets['locations']), many=True)
        from ..serializers.stockentry_serializer import PersonSerializer
        persons = targets['persons'].prefetch_related('standalone_locations', 'allocations__item')
        person_serializer = PersonSerializer(persons, many=True, context=self.get_serializer_context())
        
        return Response({
            'locations': loc_serializer.data,
            'persons': person_serializer.data
        })

    @action(detail=False, methods=['get'])
    def assignable(self, request):
        """
        Returns locations that this user may assign to other users they manage.

        - Superusers see all active locations.
        - Scoped user-managers see their own assigned locations and descendants.
          A level-0 root assignment therefore allows assigning any active
          location, while a department assignment stays inside that department.
        """
        user = request.user
        if user.is_superuser:
            queryset = self.get_queryset().filter(is_active=True)
        else:
            try:
                queryset = _with_location_serializer_relations(
                    user.profile.get_assignable_locations_for_user_management()
                )
            except UserProfile.DoesNotExist:
                queryset = Location.objects.none()

        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)
