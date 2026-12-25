'use client'

import { usePreferences } from '@/components/shell/preferences-provider'
import { Panel } from '@/components/ui/panel'
import { Switch } from '@/components/ui/switch'
import { THEME_CHOICES, type ThemeChoice } from '@/lib/theme'

const WHAT: Record<Exclude<ThemeChoice, 'system'>, string> = {
  midnight: 'Deep blue with lilac',
  espresso: 'Warm brown with amber',
  light: 'White with indigo',
  contrast: 'Black with yellow, for the clearest text',
}

/** How this browser shows the app. Each card is drawn in its own theme's colours. */
export function Appearance() {
  const { choice, setChoice, theme, powerSave, setPowerSave } = usePreferences()
  const themes = THEME_CHOICES.filter((option): option is Extract<(typeof THEME_CHOICES)[number], { id: keyof typeof WHAT }> => option.id !== 'system')
  return (
    <>
      <Panel title="Theme" note="Each one recolours the whole app: page, panels, text, charts and buttons.">
        <div className="theme-cards" role="group" aria-label="Theme">
          {themes.map((option) => (
            <button key={option.id} type="button" aria-pressed={theme === option.id} aria-label={option.label} onClick={() => setChoice(option.id)}>
              <span className="theme-shot" data-theme={option.id} aria-hidden="true">
                <span className="theme-shot-side"><i /><i /><i /><i /></span>
                <span className="theme-shot-page">
                  <span className="theme-shot-line"><b>Net</b><b className="down">−₹448</b></span>
                  <span className="theme-shot-line"><b>Target hit</b><b className="up">+₹468</b></span>
                  <em>Save</em>
                </span>
              </span>
              <span className="theme-name">
                <b>{option.label}</b>
                <small>{WHAT[option.id]}</small>
              </span>
            </button>
          ))}
        </div>
      </Panel>
      <Panel title="How it behaves" note="Kept in this browser only.">
        <ul className="set-rows">
          <li className="set-row">
            <div className="set-row-text">
              <b>Follow the computer</b>
              <p>Light when Windows is set to light, and your dark theme when it is set to dark.</p>
            </div>
            <div className="set-row-control">
              <Switch label="Follow the computer" checked={choice === 'system'} onChange={(on) => setChoice(on ? 'system' : theme)} />
            </div>
          </li>
          <li className="set-row">
            <div className="set-row-text">
              <b>Fewer animations</b>
              <p>Nothing slides or fades. It also saves battery.</p>
            </div>
            <div className="set-row-control">
              <Switch label="Fewer animations" checked={powerSave} onChange={setPowerSave} />
            </div>
          </li>
        </ul>
      </Panel>
    </>
  )
}
