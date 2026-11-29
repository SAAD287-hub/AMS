"""Project-wide DRF pagination.

The default ``PageNumberPagination`` ignores ``?page_size=`` from the query
string unless ``page_size_query_param`` is set, which silently capped admin
list pages at the global PAGE_SIZE (100). Pages like Categories need to
pull the full dataset into memory for client-side pagination of ~500 rows,
so this subclass lets callers raise the page size on a per-request basis
with a hard ceiling to avoid abuse.
"""
from rest_framework.pagination import PageNumberPagination


class StandardPagination(PageNumberPagination):
    page_size_query_param = 'page_size'
    # Upper bound for ``?page_size=`` so a client cannot drain the entire
    # table in one call. 500 comfortably fits every admin list we currently
    # paginate client-side.
    max_page_size = 500
