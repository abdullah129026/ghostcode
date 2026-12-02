"""Annotated receiver via from-import: `from imported_store import Store`
then `store: Store` and `store.create()` resolves to Store.create."""


from imported_store import Store


def make(store: Store):
    return store.create()


make(Store())
