/* Chained-attribute control: `app.state.x.allow()` is a documented open
   pattern, so `allow` stays a ghost even though `app` is a known App. */

import { App } from "./app.js";

const app = new App();
app.state.x.allow();
