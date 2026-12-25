'use client'

import { Search } from 'lucide-react'
import { openCommandPalette } from '@/components/shell/command-palette'

/** Opens the search over every page, stock and setting, for a page that has nothing else to offer. */
export function SearchButton() {
  return <button type="button" className="btn btn-primary" onClick={openCommandPalette}><Search aria-hidden="true" /> Search</button>
}
