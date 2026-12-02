/* Bare-assignment receiver: `store = new Store()` then `store.create()`
   resolves to Store.create without a declaration. */

import { Store } from "./bareStore.js";

store = new Store();
store.create();
