/* App class for the chained-attribute control: its state holds a State,
   so `app.state.x.allow()` walks through an App instance. */

import { State } from "./state.js";

export class App {
  constructor() {
    this.state = new State();
  }
}
