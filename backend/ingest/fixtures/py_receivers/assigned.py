"""Assignment-tracked receiver: `store = Store()` then `store.create()`
resolves to Store.create without any annotation."""


from assigned_store import Store

store = Store()
store.create()
