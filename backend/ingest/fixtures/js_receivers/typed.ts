/* Annotated receiver in TypeScript: `store: Store` then `store.create()`
   resolves to Store.create. */

import { Store } from "./typedStore";

function make(store: Store) {
  return store.create();
}

make(new Store());
