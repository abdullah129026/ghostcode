/* Const construction receiver: `const store = new Store()` then
   `store.create()` resolves to Store.create. */

import { Store } from "./constStore.js";

const store = new Store();
store.create();
