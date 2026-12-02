"""Annotated receiver, same file: `store: Store` then `store.create()`."""


class Store:
    def create(self):
        return 1

    def delete(self):
        return 0


def make(store: Store):
    return store.create()


make(Store())
