"""Chained-attribute control: `app.state.x.allow()` is a documented open
pattern, so `allow` stays a ghost even though `app` is a known App."""


from state import State


class App:
    def __init__(self):
        self.state = State()


app = App()
app.state.x.allow()
