import { Monitor, Moon, Sun } from 'lucide-react'
import { useTheme } from '../context/ThemeContext'
import AppearanceMenu from './AppearanceMenu'

const THEMES = [
  { id: 'system', name: 'System', description: 'Use your device setting', icon: Monitor },
  { id: 'light', name: 'Light', icon: Sun },
  { id: 'dark', name: 'Dark', icon: Moon },
]

export default function ThemeSwitcher() {
  const { themeMode, setThemeMode } = useTheme()
  const { icon } = THEMES.find(({ id }) => id === themeMode) ?? THEMES[0]
  return (
    <AppearanceMenu
      label="Appearance"
      icon={icon}
      options={THEMES.map(({ icon: Icon, ...option }) => ({
        ...option, visual: <Icon aria-hidden="true" className="ml-1 h-4 w-4 text-muted" />,
      }))}
      value={themeMode}
      onChange={setThemeMode}
    />
  )
}
