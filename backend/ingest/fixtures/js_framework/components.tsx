/* React class components (v2 item 2, slice 1): React invokes the
   lifecycle methods, so they are never ghosts on a component class.
   The rule stays tight: the same method name on a non-component
   class stays flaggable, and a helper method on a component is
   still a ghost. */

import React, { Component } from "react";

export class Boundary extends React.Component {
  static getDerivedStateFromError(e) {
    return { e };
  }

  componentDidCatch(e) {}

  componentDidMount() {}

  render() {
    return null;
  }

  helper() {
    return 1;
  }
}

export class Page extends Component {
  componentDidMount() {}

  render() {
    return null;
  }
}

class Renderer {
  render() {
    return null;
  }
}

class Custom extends Widget {
  render() {
    return null;
  }
}
