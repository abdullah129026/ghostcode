"""Factory control: `store = make_store()` records no type, so
`store.create()` cannot be chased to Store and create stays a ghost."""


from factory_store import Store


def make_store():
    return Store()


store = make_store()
store.create()
