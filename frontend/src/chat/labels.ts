/** Names of the lookups and record systems, as staff know them. */

const TOOL_NAMES: Partial<Record<string, string>> = {
  get_exhibit: 'Exhibit records',
  get_transport: 'Transport records',
}

const SYSTEM_NAMES: Partial<Record<string, string>> = {
  collections: 'Collections',
  fleet: 'Fleet',
  carrier: 'Carrier',
}

export function toolName(tool: string): string {
  return TOOL_NAMES[tool] ?? tool
}

// What a lookup that found nothing came back with; a found record needs no note.
const LOOKUP_NOTES: Partial<Record<string, string>> = {
  not_found: 'no matching record',
  unavailable: 'the system did not answer',
}

export function systemName(system: string): string {
  return SYSTEM_NAMES[system] ?? system
}

export function lookupNote(outcome: string): string | null {
  return outcome === 'found' ? null : (LOOKUP_NOTES[outcome] ?? 'no result')
}

// What the assistant is doing, by the step it reported; search and lookup run side by side.
const STEP_LABELS: Partial<Record<string, string>> = {
  clean: 'Hiding personal data…',
  search: 'Searching documents and records…',
  tool_choice: 'Searching documents and records…',
  lookup: 'Looking up the record…',
  answer: 'Writing the answer…',
  check: 'Checking the answer against its sources…',
  store: 'Checking the answer against its sources…',
}

export function stepLabel(step: string | null): string {
  return (step === null ? undefined : STEP_LABELS[step]) ?? 'Answering…'
}

const LANGUAGE_NAMES: Partial<Record<string, string>> = {
  en: 'English',
  de: 'German',
  fr: 'French',
  uk: 'Ukrainian',
}

/** The name of a document's language, for the note under an excerpt. */
export function languageName(code: string): string {
  return LANGUAGE_NAMES[code] ?? code.toUpperCase()
}

/** "Venue B", "Venues A, C" or "No venues", as the sidebar and a chat's header name them. */
export function venueNames(venues: readonly string[]): string {
  if (venues.length === 0) {
    return 'No venues'
  }
  return `${venues.length === 1 ? 'Venue' : 'Venues'} ${venues.join(', ')}`
}
