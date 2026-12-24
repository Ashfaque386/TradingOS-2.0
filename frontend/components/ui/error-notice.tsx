/** A failed load, said in words, with a way to try again. Replaces a spinner that never ends. */
export function ErrorNotice({
  message,
  onRetry,
  className = '',
}: {
  message: string
  onRetry?: () => void
  className?: string
}) {
  return (
    <div role="alert" className={`notice-error ${className}`}>
      <span>{message}</span>
      {onRetry && (
        <button type="button" onClick={onRetry} className="btn btn-small shrink-0">
          Try again
        </button>
      )}
    </div>
  )
}
