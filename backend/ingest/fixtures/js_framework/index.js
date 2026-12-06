/* Entry point for the framework-awareness fixture app (root index
   convention). Imports the component file and the router so neither
   is a file ghost; next.config.js is an entry by framework rule. */

import { Boundary, Page } from "./components.tsx";
import { routes } from "./lib/router.js";

// The imports are the point: a named import counts as a use, so the
// component classes stay live. Referencing them here keeps the
// imports used.
void Boundary;
void Page;
void routes;
