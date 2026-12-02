"""Store class for the factory-call control: a lowercase factory records
no receiver type, so `store.create()` must stay unresolved."""


class Store:
    def create(self):
        return 1

    def delete(self):
        return 0
