/* Factory control: `const store = createStore()` records no type, so
   `store.create()` cannot be chased to Store and create stays a ghost. */

import { Store } from "./factoryStore.js";

function createStore() {
  return new Store();
}

const store = createStore();
store.create();
