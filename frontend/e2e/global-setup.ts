import fs from 'node:fs'
import path from 'node:path'

// The Agent Gateway specs edit config/tradingos.config.json, the real file in the checkout (the backend
// watches it). They undo their edits through the API, but the backend writes the file back in its own
// JSON layout, so the bytes differ from the committed ones and the checkout is left changed. That change
// was once committed by mistake. This keeps the file as it was before the run: read now, written back
// after the last spec (Playwright runs the returned teardown even when specs fail). Nothing is written
// when the file is unchanged.
export const GATEWAY_CONFIG = path.resolve(__dirname, '../../config/tradingos.config.json')

export default function globalSetup(): () => void {
  const before = fs.existsSync(GATEWAY_CONFIG) ? fs.readFileSync(GATEWAY_CONFIG) : null
  return () => {
    if (before === null) return
    const after = fs.existsSync(GATEWAY_CONFIG) ? fs.readFileSync(GATEWAY_CONFIG) : null
    if (after === null || !after.equals(before)) {
      fs.writeFileSync(GATEWAY_CONFIG, before)
      console.log('Restored config/tradingos.config.json to its state before the run.')
    }
  }
}
