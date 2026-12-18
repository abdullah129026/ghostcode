/* Barrel entry for @acme/core (v2 item 6): the package.json main
   points at a dist build that is not in the checkout, so resolution
   lands on this source index and chases the re-export to greet.ts. */

export { greet } from "./greet";
