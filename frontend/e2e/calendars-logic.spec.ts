import { expect, test } from '@playwright/test'
import type { FetchStatus, HolidayEntry, NseCalendarState } from '../lib/api'
import { changesInWords, closuresByMonth, datesStatus, dayNear, holidayTag, nseStatus } from '../lib/calendars'

// Settings > NSE calendar and Economic calendar: what each says about checking itself. No browser, no backend.

const nse = (over: Partial<NseCalendarState> = {}): NseCalendarState => ({
  enabled: true, checked_at: '2026-12-25T02:20:00Z', read_at: '2026-12-25T02:20:00Z', problem: null, list_url: null, muhurat: null, changed_at: null, changes: [],
  ...over,
})
const holiday = (over: Partial<HolidayEntry> = {}): HolidayEntry => ({
  date: '2027-03-22', weekday: 'Monday', name: 'Holi', source: 'NSE', origin: 'nse', on_nse_list: true, on_weekend: false,
  ...over,
})

test.describe('how the check of NSE’s list is doing', () => {
  test('up to date says who checks, how often, and when it last did', () => {
    expect(nseStatus(nse())).toEqual({
      tone: 'ok',
      title: 'Up to date',
      text: 'The Macro agent checks NSE every morning at 7:50 AM and tells you if a date changes. It last did on 25 Dec 2026, 7:50 AM.',
    })
  })

  test('a problem is said as the server put it, with what it means for the dates', () => {
    const status = nseStatus(nse({ problem: 'NSE did not answer (403).', read_at: '2026-12-20T02:20:00Z' }))
    expect(status.tone).toBe('warn')
    expect(status.text).toBe('NSE did not answer (403). Nothing below was changed. It was last read on 20 Dec 2026, 7:50 AM.')
    expect(nseStatus(nse({ problem: 'no answer', read_at: null })).text).toBe('no answer. Nothing below was changed.')
  })

  test('switched off, and never checked, are not "up to date"', () => {
    expect(nseStatus(nse({ enabled: false })).title).toBe('Not checked daily')
    expect(nseStatus(nse({ checked_at: null, read_at: null })).title).toBe('Not checked yet')
  })
})

test.describe('how the check of the economic dates is doing', () => {
  const dates = (over: Partial<FetchStatus> = {}): FetchStatus => ({ pipeline: 'macro_dates', status: 'success', completed_at: '2026-12-25T02:20:00Z', failed: [], error: null, ...over })

  test('says when it last read both, or which could not be read', () => {
    expect(datesStatus(dates(), true)).toEqual({ tone: 'ok', title: 'Up to date', text: 'The Macro agent checks RBI and MOSPI every morning at 8:05 AM. It last did on 25 Dec 2026, 7:50 AM.' })
    const partial = datesStatus(dates({ status: 'partial', failed: ['mospi'], error: 'MOSPI’s calendar has a new layout' }), true)
    expect(partial).toEqual({ tone: 'warn', title: 'One source could not be read', text: 'MOSPI’s calendar has a new layout. Dates already below stay as they are.' })
    expect(datesStatus(dates({ status: 'failed' }), true).title).toBe('The dates could not be read')
    expect(datesStatus(dates({ status: null, completed_at: null }), true).title).toBe('Not checked yet')
    expect(datesStatus(dates(), false).tone).toBe('warn')
  })
})

test('what a check changed, in one line', () => {
  expect(changesInWords([
    { day: '2027-03-22', name: 'Holi', what: 'added' },
    { day: '2027-03-10', name: 'Eid-Ul-Fitr', what: 'dropped' },
    { day: '2027-11-10', name: 'Prakash Gurpurb', what: 'renamed' },
  ])).toBe('Holi added on 22 Mar 2027; Eid-Ul-Fitr taken out of 10 Mar 2027; Prakash Gurpurb renamed on 10 Nov 2027')
})

test('the months count weekdays shut, not weekend holidays', () => {
  const months = closuresByMonth([holiday(), holiday({ date: '2027-03-26' }), holiday({ date: '2027-08-15', on_weekend: true }), holiday({ date: '2027-12-24' })])
  expect(months).toEqual([0, 0, 2, 0, 0, 0, 0, 0, 0, 0, 0, 1])
})

test('a holiday says where it came from, and one NSE does not list stands out', () => {
  expect(holidayTag(holiday())).toEqual({ text: 'From NSE', tone: '' })
  // yours, and on NSE's list too: nothing to look at
  expect(holidayTag(holiday({ origin: 'settings' }))).toEqual({ text: 'From NSE', tone: '' })
  expect(holidayTag(holiday({ origin: 'settings', on_nse_list: null }))).toEqual({ text: 'Added by hand', tone: '' })
  expect(holidayTag(holiday({ origin: 'settings', on_nse_list: false }))).toEqual({ text: 'Not on NSE’s list', tone: 'tag-warn' })
  expect(holidayTag(holiday({ origin: 'built_in', on_nse_list: null }))).toEqual({ text: 'Same day every year', tone: '' })
  expect(holidayTag(holiday({ origin: 'file', on_nse_list: null }))).toEqual({ text: 'From the calendar file', tone: '' })
})

test('a day carries its year only when that is not this one', () => {
  expect(dayNear('2026-12-28', '2026-12-25')).toBe('Mon 28 Dec')
  expect(dayNear('2027-02-05', '2026-12-25')).toBe('Fri 5 Feb 2027')
})
