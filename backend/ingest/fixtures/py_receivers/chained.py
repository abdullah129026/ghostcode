"""Chained assignment receiver: `a = b = Store()` then both `a.create()`
and `b.create()` resolve to Store.create."""


from chained_store import Store

a = b = Store()
a.create()
b.create()
