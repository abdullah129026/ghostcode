/* Store class for the factory-call control: a factory without `new`
   records no receiver type, so `store.create()` must stay unresolved. */

export class Store {
  create() {
    return 1;
  }

  delete() {
    return 0;
  }
}
