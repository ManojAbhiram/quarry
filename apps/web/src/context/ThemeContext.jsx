import { createContext, useContext, useEffect, useState } from 'react';
import { STORAGE_KEYS } from '../config/constants';
import { applyPalette, getSavedPalette } from '../config/palettes';

// Apply the saved palette at import time, before React's first paint, so there is no flash of the default.
applyPalette(getSavedPalette());

const ThemeContext = createContext();
const DARK_MODE_QUERY = '(prefers-color-scheme: dark)';

export function ThemeProvider({ children }) {
  const [themeMode, setThemeMode] = useState(() => {
    try {
      const saved = localStorage.getItem(STORAGE_KEYS.THEME);
      if (saved === 'dark' || saved === 'light') return saved;
    } catch { /* storage can be unavailable */ }
    return 'system';
  });
  const [prefersDark, setPrefersDark] = useState(() => window.matchMedia(DARK_MODE_QUERY).matches);
  const theme = themeMode === 'system' ? (prefersDark ? 'dark' : 'light') : themeMode;

  const [palette, setPaletteState] = useState(getSavedPalette);
  const setPalette = (id) => {
    applyPalette(id);
    setPaletteState(id);
  };

  useEffect(() => {
    const root = window.document.documentElement;
    root.classList.remove('light', 'dark');
    root.classList.add(theme);
  }, [theme]);

  useEffect(() => {
    try {
      // The pre-paint theme script already treats a missing override as the system preference.
      if (themeMode === 'system') localStorage.removeItem(STORAGE_KEYS.THEME);
      else localStorage.setItem(STORAGE_KEYS.THEME, themeMode);
    } catch { /* storage can be unavailable */ }
  }, [themeMode]);

  useEffect(() => {
    const mq = window.matchMedia(DARK_MODE_QUERY);
    const handleChange = (e) => setPrefersDark(e.matches);
    mq.addEventListener('change', handleChange);
    return () => mq.removeEventListener('change', handleChange);
  }, []);

  return (
    <ThemeContext.Provider value={{ themeMode, setThemeMode, palette, setPalette }}>
      {children}
    </ThemeContext.Provider>
  );
}

export const useTheme = () => useContext(ThemeContext);
