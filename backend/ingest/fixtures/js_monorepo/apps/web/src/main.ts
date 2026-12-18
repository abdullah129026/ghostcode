/* Entry point for the web package: defines nothing, only calls, so
   it is run, not imported. Imports @acme/core by package name
   (barrel re-export), by subpath, and ./render relatively inside
   its own package. */

import { greet } from "@acme/core";
import { util } from "@acme/core/src/util";
import { render } from "./render";

greet();
util();
render();
