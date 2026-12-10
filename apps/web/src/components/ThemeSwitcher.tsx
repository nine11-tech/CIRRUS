import { useEffect, useLayoutEffect, useState } from "react";
import { Icon } from "./Icon.js";

const preferenceKey = "cirrus-theme";
const systemQuery = "(prefers-color-scheme: dark)";
type Theme = "light" | "dark";

function readPreference(): Theme | null {
  try {
    const saved = window.localStorage.getItem(preferenceKey);
    return saved === "light" || saved === "dark" ? saved : null;
  } catch {
    return null;
  }
}

export function ThemeSwitcher() {
  const [preference, setPreference] = useState(readPreference);
  const [systemDark, setSystemDark] = useState(() => window.matchMedia(systemQuery).matches);
  const theme = preference ?? (systemDark ? "dark" : "light");
  const next = theme === "dark" ? "light" : "dark";

  useEffect(() => {
    const scheme = window.matchMedia(systemQuery);
    const update = () => setSystemDark(scheme.matches);
    update();
    scheme.addEventListener("change", update);
    return () => scheme.removeEventListener("change", update);
  }, []);

  useLayoutEffect(() => {
    document.documentElement.dataset.theme = theme;
  }, [theme]);

  return (
    <button className="theme-switch" type="button" aria-label={`Switch to ${next} theme`}
      title={`Switch to ${next} theme`} onClick={() => {
        setPreference(next);
        try {
          window.localStorage.setItem(preferenceKey, next);
        } catch {
          // The selected theme still applies for the current visit.
        }
      }}>
      <span className={theme === "light" ? "theme-selected" : undefined}><Icon name="sun" /></span>
      <span className={theme === "dark" ? "theme-selected" : undefined}><Icon name="moon" /></span>
    </button>
  );
}
