/* `render` is live via the relative import inside the web package.
   `unused` is the second control: an unused export in the importing
   package stays a ghost too. */

export function render() {
  return "rendered by web";
}

export function unused() {
  return "exported but never imported";
}
