/* Live via the barrel re-export in index.ts, imported cross-package
   by name from apps/web. `unused` is the control: exported from a
   workspace package but never imported anywhere, so it stays a
   ghost. Resolving the package must not make the whole package
   live. */

export function greet() {
  return "hello from core";
}

export function unused() {
  return "exported but never imported";
}
