import { Palette } from 'lucide-react'
import { useTheme } from '../context/ThemeContext'
import { PALETTES, swatches } from '../config/palettes'
import AppearanceMenu from './AppearanceMenu'

const OPTIONS = PALETTES.map(({ id, name, note }) => ({
  id,
  name,
  description: note,
  visual: (
    <span className="flex shrink-0 -space-x-1.5" aria-hidden="true">
      {swatches(id).map((hex, index) => (
        <span key={index} className="h-5 w-5 rounded-full ring-2 ring-surface" style={{ backgroundColor: hex }} />
      ))}
    </span>
  ),
}))

export default function PaletteSwitcher({ align = 'right' }) {
  const { palette, setPalette } = useTheme()

  return (
    <AppearanceMenu label="Colour palette" icon={Palette} options={OPTIONS} value={palette} onChange={setPalette} align={align} />
  )
}
