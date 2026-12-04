import time

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import OperationalError, transaction
from django.db.models import Exists, OuterRef, ProtectedError

from inventory.models import (
    Category,
    Item,
    Location,
    StockEntry,
    StockEntryItem,
    StockRegister,
)


class DeletionBlocked(Exception):
    def __init__(self, blockers):
        self.blockers = list(blockers)
        super().__init__("Delete is blocked by existing dependencies.")


SQLITE_LOCK_RETRY_DELAYS = (0.15, 0.35, 0.75)


def _is_database_locked_error(exc):
    message = str(exc).lower()
    return "database is locked" in message or "database table is locked" in message


def _has(queryset_or_manager):
    return queryset_or_manager.exists()


def _has_related(instance, related_name, to_attr=None):
    if to_attr and hasattr(instance, to_attr):
        return bool(getattr(instance, to_attr))
    prefetched = getattr(instance, '_prefetched_objects_cache', {})
    if related_name in prefetched:
        return bool(prefetched[related_name])
    return _has(getattr(instance, related_name).all())


# ---------------------------------------------------------------------------
# EXISTS annotations
#
# Computing blockers from the instance costs one EXISTS per relation per row,
# so a list page spends queries proportional to page size times relation count
# (131 categories cost 922 queries before this). Annotating the same checks as
# correlated EXISTS subqueries resolves them inside the page query itself, at
# a fixed cost regardless of page size, and adds no joins so there is no
# multi-valued join explosion. Relation metadata is read off the model graph
# rather than hardcoded, so a renamed field surfaces as an error here instead
# of silently reporting "no blockers".
#
# The blocker helpers below read an annotation when the queryset supplied one
# and otherwise fall back to the per-instance EXISTS, so single-object callers
# (the delete endpoints) keep working unchanged.
# ---------------------------------------------------------------------------

ANNOTATION_PREFIX = 'blocker_has_'


def _exists_subquery(model, accessor, outer_ref):
    """Build `Exists(related.filter(<fk>=outer_ref))` for a reverse accessor."""
    for rel in model._meta.related_objects:
        if rel.get_accessor_name() == accessor:
            manager = rel.related_model._default_manager
            return Exists(manager.filter(**{rel.field.name: outer_ref}))
    raise ValueError(f"{model.__name__} has no reverse accessor {accessor!r}")


def _annotations(model, checks, outer_ref, alias_prefix):
    """Map alias -> Exists() for every relation named in `checks`.

    Indexes rather than unpacks, because the location checks carry an extra
    `releasable` element the category and stock-register ones do not.
    """
    out = {}
    for check in checks:
        for accessor in check[1]:
            out[f"{alias_prefix}{accessor}"] = _exists_subquery(model, accessor, outer_ref)
    return out


def _flag(instance, accessor, alias_prefix=ANNOTATION_PREFIX, source=None):
    """True when `accessor` has rows, preferring an EXISTS annotation.

    `source` is the object carrying the annotation when it differs from the
    object being checked, which is how a location's auto-created store is
    resolved from an annotation on the parent row.
    """
    carrier = instance if source is None else source
    annotated = getattr(carrier, f"{alias_prefix}{accessor}", None)
    if annotated is not None:
        return bool(annotated)
    return _has(getattr(instance, accessor).all())


# (alias group, reverse accessors OR-ed together, message)
_CATEGORY_CHECKS = (
    ('subcategories', ('subcategories',), "This category has subcategories."),
    ('items', ('items',), "This category is linked to inventory items."),
    (
        'depreciation_asset_classes',
        ('depreciation_asset_classes',),
        "This category is linked to depreciation asset classes.",
    ),
)


def category_blocker_annotations():
    """Annotations a Category list queryset should add to avoid per-row EXISTS."""
    return _annotations(Category, _CATEGORY_CHECKS, OuterRef('pk'), ANNOTATION_PREFIX)


def category_delete_blockers(category, *, cascade_subcategories=False):
    blockers = []
    for group, accessors, message in _CATEGORY_CHECKS:
        if group == 'subcategories' and cascade_subcategories:
            continue
        if any(_flag(category, accessor) for accessor in accessors):
            blockers.append(message)
    return blockers


def bulk_item_delete_blockers(item_ids):
    """
    Compute delete blockers for many items with a fixed number of queries
    (one per dependency type) instead of ~10 EXISTS queries per item.
    Returns {item_id: [blocker messages]} using the same messages as
    item_delete_blockers.
    """
    from inventory.models import (
        FixedAssetRegisterEntry,
        InspectionItem,
        ItemBatch,
        ItemInstance,
        MaintenanceMeterReading,
        MaintenancePlan,
        MaintenanceWorkOrder,
        MovementHistory,
        StockAllocation,
        StockRecord,
    )

    item_ids = list(item_ids)
    if not item_ids:
        return {}

    def ids_with(model):
        return set(model.objects.filter(item_id__in=item_ids).values_list('item_id', flat=True).distinct())

    checks = [
        (ids_with(StockRecord), "This item has inventory balance or distribution history."),
        (ids_with(StockEntryItem), "This item is used in stock entries."),
        (ids_with(ItemInstance), "This item has item instances."),
        (ids_with(ItemBatch), "This item has item batches."),
        (ids_with(StockAllocation), "This item is used in stock allocations."),
        (ids_with(InspectionItem), "This item is linked to inspection certificates."),
        (ids_with(MovementHistory), "This item has movement history."),
        (ids_with(FixedAssetRegisterEntry), "This item is capitalized in the fixed asset register."),
        (
            ids_with(MaintenancePlan) | ids_with(MaintenanceWorkOrder) | ids_with(MaintenanceMeterReading),
            "This item is linked to maintenance records.",
        ),
    ]

    blockers = {item_id: [] for item_id in item_ids}
    for blocked_ids, message in checks:
        for item_id in blocked_ids:
            if item_id in blockers:
                blockers[item_id].append(message)
    return blockers


def item_delete_blockers(item):
    blockers = []
    if _has(item.stock_records.all()):
        blockers.append("This item has inventory balance or distribution history.")
    if StockEntryItem.objects.filter(item=item).exists():
        blockers.append("This item is used in stock entries.")
    if _has(item.instances.all()):
        blockers.append("This item has item instances.")
    if _has(item.batches.all()):
        blockers.append("This item has item batches.")
    if _has(item.allocations.all()):
        blockers.append("This item is used in stock allocations.")
    if _has(item.inspection_items.all()):
        blockers.append("This item is linked to inspection certificates.")
    if _has(item.movements.all()):
        blockers.append("This item has movement history.")
    if _has(item.fixed_asset_entries.all()):
        blockers.append("This item is capitalized in the fixed asset register.")
    if _has(item.maintenance_plans.all()) or _has(item.maintenance_work_orders.all()) or _has(item.maintenance_meter_readings.all()):
        blockers.append("This item is linked to maintenance records.")
    return blockers


# (group, reverse accessors OR-ed together, message, releasable)
#
# `releasable` says whether a cascading delete may ignore this blocker. It is
# NOT a judgement call — it mirrors the on_delete the schema already declares:
#
#   releasable=True   the FK is CASCADE (stock_records, stock_registers),
#                     or the link is a plain m2m row
#                     (assigned_users, persons). Deleting the location
#                     resolves these without touching anything else.
#   releasable=False  the FK is PROTECT. The database refuses the delete
#                     regardless of what this function returns, so the check
#                     stays in order to answer with a readable reason instead
#                     of a raw ProtectedError.
#
# A cascading delete can therefore drop a location tree and its empty
# registers, but never anything carrying transactional history.
_LOCATION_DIRECT_CHECKS = (
    ('assigned_users', ('assigned_users',), "{label} is assigned to users.", True),
    ('persons', ('persons',), "{label} is linked to people records.", True),
    ('inspections', ('inspections',), "{label} is linked to inspections.", False),
    (
        'stock_records',
        ('stock_records',),
        "{label} has inventory balance or distribution history.",
        True,
    ),
    ('stock_registers', ('stock_registers',), "{label} has stock registers.", True),
    (
        'entries',
        ('outgoing_entries', 'incoming_entries'),
        "{label} is used in stock entries.",
        False,
    ),
    (
        'allocations',
        ('outgoing_allocations', 'incoming_allocations'),
        "{label} is used in stock allocations.",
        False,
    ),
    ('instances', ('instances',), "{label} has item instances.", False),
    (
        'movements',
        ('outgoing_movements', 'incoming_movements'),
        "{label} has movement history.",
        False,  # PROTECT since audit M-22 / D-4; it used to be SET_NULL
    ),
    (
        'maintenance',
        ('maintenance_work_orders', 'maintenance_meter_readings'),
        "{label} is linked to maintenance records.",
        False,
    ),
)

# A location's auto-created store is checked too, so its flags are annotated on
# the parent row through the OneToOne and read back under this second prefix.
AUTO_STORE_ANNOTATION_PREFIX = 'blocker_store_has_'


def location_blocker_annotations():
    """Annotations a Location list queryset should add to avoid per-row EXISTS."""
    annotations = _annotations(
        Location, _LOCATION_DIRECT_CHECKS, OuterRef('pk'), ANNOTATION_PREFIX
    )
    annotations[f'{ANNOTATION_PREFIX}child_locations'] = _exists_subquery(
        Location, 'child_locations', OuterRef('pk')
    )
    # Same checks again, correlated to this row's auto_created_store.
    annotations.update(
        _annotations(
            Location,
            _LOCATION_DIRECT_CHECKS,
            OuterRef('auto_created_store'),
            AUTO_STORE_ANNOTATION_PREFIX,
        )
    )
    annotations[f'{AUTO_STORE_ANNOTATION_PREFIX}child_locations'] = _exists_subquery(
        Location, 'child_locations', OuterRef('auto_created_store')
    )
    return annotations


def _direct_location_blockers(
    location,
    label="This location",
    *,
    alias_prefix=ANNOTATION_PREFIX,
    source=None,
    cascade=False,
):
    blockers = []
    for _, accessors, message, releasable in _LOCATION_DIRECT_CHECKS:
        if cascade and releasable:
            continue
        if any(
            _flag(location, accessor, alias_prefix=alias_prefix, source=source)
            for accessor in accessors
        ):
            blockers.append(message.format(label=label))
    return blockers


def location_delete_blockers(location, *, cascade=False):
    """Reasons this location cannot be deleted.

    With cascade=True the caller accepts that the location's sub-tree, its
    stock records and its (empty) stock registers go with it — those are
    CASCADE in the schema. Everything carrying transactional history is
    PROTECT and still blocks, so a cascading delete cannot destroy an audit
    trail: a register that has stock-entry lines or inspection records
    refuses to be deleted at the database level too.
    """
    blockers = []
    auto_store_id = location.auto_created_store_id

    # "Has sub-locations" ignores the auto-created store, which is reported
    # separately below. The annotation covers all children, so when it says
    # there are none we can skip the query; when it says there are some we
    # still need the exclude to know whether any are real sub-locations.
    if not cascade:
        any_children = getattr(location, f'{ANNOTATION_PREFIX}child_locations', None)
        if any_children is None or any_children:
            child_locations = location.child_locations.all()
            non_auto_children = (
                child_locations.exclude(pk=auto_store_id) if auto_store_id else child_locations
            )
            if _has(non_auto_children):
                blockers.append("This location has sub-locations.")

    blockers.extend(_direct_location_blockers(location, cascade=cascade))

    if auto_store_id:
        auto_store = location.auto_created_store
        store_blockers = _direct_location_blockers(
            auto_store,
            label="The auto-created main store",
            alias_prefix=AUTO_STORE_ANNOTATION_PREFIX,
            source=location,
            cascade=cascade,
        )
        if not cascade and _flag(
            auto_store,
            'child_locations',
            alias_prefix=AUTO_STORE_ANNOTATION_PREFIX,
            source=location,
        ):
            store_blockers.append("The auto-created main store has child locations.")
        blockers.extend(store_blockers)

    # A cascading delete reaches the whole sub-tree, so every descendant must
    # also be free of protected history — otherwise the database aborts the
    # delete partway and the caller gets a bare ProtectedError.
    if cascade:
        for descendant in _descendant_locations(location):
            blockers.extend(
                _direct_location_blockers(
                    descendant,
                    label=f"Sub-location '{descendant.name}'",
                    cascade=True,
                )
            )

    return blockers


def _descendant_locations(location):
    """Every location beneath `location`, breadth-first, without recursion."""
    seen = {location.pk}
    frontier = [location.pk]
    out = []
    while frontier:
        children = list(
            Location.objects.filter(parent_location_id__in=frontier).exclude(pk__in=seen)
        )
        if not children:
            break
        out.extend(children)
        seen.update(child.pk for child in children)
        frontier = [child.pk for child in children]
    return out


_STOCK_REGISTER_CHECKS = (
    (
        'entry_lines',
        ('source_items', 'dest_items'),
        "This stock register is used in stock entry lines.",
    ),
    (
        'inspection_records',
        ('inspection_items_source', 'inspection_items_central'),
        "This stock register is used in inspection records.",
    ),
)


def stock_register_blocker_annotations():
    """Annotations a StockRegister list queryset should add to avoid per-row EXISTS."""
    return _annotations(
        StockRegister, _STOCK_REGISTER_CHECKS, OuterRef('pk'), ANNOTATION_PREFIX
    )


def stock_register_delete_blockers(register):
    blockers = []
    for _, accessors, message in _STOCK_REGISTER_CHECKS:
        if any(_flag(register, accessor) for accessor in accessors):
            blockers.append(message)
    return blockers


def stock_entry_delete_blockers(entry):
    blockers = []
    if entry.status != "DRAFT":
        blockers.append("This stock entry is an audit record; cancel it instead of deleting it.")
    if _has_related(entry, "correction_entries", "prefetched_correction_entries"):
        blockers.append("This stock entry has linked generated entries.")
    if _has_related(entry, "correction_requests", "prefetched_correction_requests") or _has_related(entry, "generated_by_correction_requests"):
        blockers.append("This stock entry is linked to correction requests.")
    if _has_related(entry, "movements") or _has_related(entry, "allocations"):
        blockers.append("This stock entry has movement or allocation history.")
    return blockers


def get_delete_blockers(instance, *, cascade_subcategories=False, cascade_locations=False):
    if isinstance(instance, Category):
        return category_delete_blockers(instance, cascade_subcategories=cascade_subcategories)
    if isinstance(instance, Item):
        return item_delete_blockers(instance)
    if isinstance(instance, Location):
        return location_delete_blockers(instance, cascade=cascade_locations)
    if isinstance(instance, StockRegister):
        return stock_register_delete_blockers(instance)
    if isinstance(instance, StockEntry):
        return stock_entry_delete_blockers(instance)
    return []


def can_delete(instance):
    return not get_delete_blockers(instance)


def delete_with_policy(instance, *, cascade_subcategories=False, cascade_locations=False):
    blockers = get_delete_blockers(
        instance,
        cascade_subcategories=cascade_subcategories,
        cascade_locations=cascade_locations,
    )
    if blockers:
        raise DeletionBlocked(blockers)

    for delay in (*SQLITE_LOCK_RETRY_DELAYS, None):
        try:
            with transaction.atomic():
                instance.delete()
            return
        except OperationalError as exc:
            if _is_database_locked_error(exc) and delay is not None:
                time.sleep(delay)
                continue
            if _is_database_locked_error(exc):
                raise DeletionBlocked(["The database is temporarily locked. Please retry in a moment."])
            raise
        except ProtectedError:
            raise DeletionBlocked(["This record is linked to existing records and cannot be deleted."])
        except DjangoValidationError as exc:
            if hasattr(exc, "messages"):
                raise DeletionBlocked(exc.messages)
            raise DeletionBlocked([str(exc)])
