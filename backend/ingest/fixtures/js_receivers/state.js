/* State class for the chained-attribute control: `allow` is only ever
   called through `app.state.x.allow()`, which the analyzer cannot track. */

export class State {
  allow() {
    return true;
  }
}
