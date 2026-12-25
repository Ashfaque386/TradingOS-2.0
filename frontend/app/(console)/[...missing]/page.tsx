import { notFound } from 'next/navigation'

/** Any address that is not a page, so that the answer keeps the menu around it (../not-found.tsx). */
export default function MissingPage() {
  notFound()
}
