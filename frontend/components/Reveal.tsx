"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { cn } from "@/lib/utils";

// Scroll reveal that replays in both directions: the observer re-arms on
// exit, so scrolling back up hides the element again and re-entering
// replays the motion. Resting state equals end state: before JS runs there
// is no data-reveal attribute, so content is fully visible and nothing can
// get stuck hidden. The trigger fires before the element enters view
// (rootMargin), so the animation is already running when it arrives.
// Reduced motion renders the final state at once (globals.css).
export default function Reveal({
  children,
  variant = "up",
  delay = 0,
  className,
}: {
  children: ReactNode;
  variant?: "up" | "fade";
  delay?: number;
  className?: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [state, setState] = useState<"hidden" | "shown" | null>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const obs = new IntersectionObserver(
      ([entry]) => setState(entry.isIntersecting ? "shown" : "hidden"),
      { rootMargin: "0px 0px -8% 0px", threshold: 0.05 },
    );
    obs.observe(el);
    return () => obs.disconnect();
  }, []);

  return (
    <div
      ref={ref}
      data-reveal={state ?? undefined}
      data-variant={variant}
      style={delay ? { animationDelay: `${delay}ms` } : undefined}
      className={cn("reveal", className)}
    >
      {children}
    </div>
  );
}
