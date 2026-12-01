import { memo, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { motion } from 'motion/react'
import { Copy, DownloadSimple, File, Image, PushPin, TextAa, TextAlignLeft, TrashSimple } from '@phosphor-icons/react'
import { recordTitle, sourceName, useT } from '../../app/i18n'
import type { HistoryRecord } from '../../app/types'
import { LiquidGlass } from '../../shared/ui/liquid/LiquidGlass'
import { useLensGroup } from '../../shared/ui/liquid/useLiquidLens'
import { SPRING_SMOOTH } from '../../shared/ui/motionTokens'
import { capsuleRef } from './capsuleHole'

/**
 * Puts the row's meteor lap on the page clock (start time 0), the same for every row, so the
 * meteor carries on round the next row from where it was rather than starting a new lap.
 */
function syncMeteor(card: HTMLElement) {
  const edge = card.querySelector<HTMLElement>('.panel-card-edge')
  if (!edge || typeof edge.getAnimations !== 'function' || typeof CSSAnimation === 'undefined') return
  for (const animation of edge.getAnimations()) {
    if (animation instanceof CSSAnimation && animation.animationName === 'row-meteor') {
      animation.startTime = 0
    }
  }
}

const TYPE_ICONS = {
  text: TextAlignLeft,
  rich_text: TextAa,
  image: Image,
  file: File,
} as const

function SourceAvatar({ record, source }: { record: HistoryRecord; source: string }) {
  const [iconError, setIconError] = useState(false)
  const glyph = record.sourceGlyph || record.sourceApp.slice(0, 2).toUpperCase()
  const TypeIcon = TYPE_ICONS[record.type] ?? TextAlignLeft
  const badge = (
    <span className="record-avatar-badge">
      <TypeIcon size={9} weight="bold" />
    </span>
  )

  // The app's own icon, as the backend read it from its exe; the lettered bead is the fallback.
  if (record.sourceIcon && !iconError) {
    return (
      <span className="record-avatar is-app" aria-hidden="true" title={source}>
        <img alt="" className="record-app-icon" draggable={false} onError={() => setIconError(true)} src={record.sourceIcon} />
        {badge}
      </span>
    )
  }

  return (
    <span className={`record-avatar is-${record.type}`} aria-hidden="true" title={source}>
      <span>{glyph}</span>
      {badge}
    </span>
  )
}

function PreviewAvatar({ record, source, title }: { record: HistoryRecord; source: string; title: string }) {
  const [imgError, setImgError] = useState(false)

  if (record.type === 'image' && record.imagePath && !imgError) {
    return (
      <img
        alt={title}
        className="record-preview-image"
        height={38}
        // The backend's small copy once it exists: decoding the original (often a 3000px
        // screenshot) for this square stalled the page each time the row came into view.
        src={record.imagePreview ?? record.imagePath}
        width={38}
        onError={() => setImgError(true)}
      />
    )
  }

  return <SourceAvatar record={record} source={source} />
}

interface HistoryCardProps {
  record: HistoryRecord
  /** "3m ago", worked out by the list when it is shown, so only rows whose label changed re-render. */
  timeLabel: string
  isActive: boolean
  /** The list's rows: a new value whenever rows come, go or change, so the rows re-measure and slide. */
  layoutKey: unknown
  onActivate: (recordId: string) => void
  onDelete: (recordId: string) => void
  onPinToggle: (recordId: string) => void
  onCopy: (recordId: string) => void
  onPlainTextPaste?: (recordId: string) => void
  onPrimaryAction?: (recordId: string) => void
  onSaveImage?: (recordId: string) => void
  observeVisibility?: (element: HTMLElement, onChange: (near: boolean) => void) => () => void
}

// Memoised: moving the pointer down the list re-renders only the row it left and the one it
// entered, not every row.
export const HistoryCard = memo(function HistoryCard({
  record,
  timeLabel,
  isActive,
  layoutKey,
  onActivate,
  onDelete,
  onPinToggle,
  onCopy,
  onPlainTextPaste,
  onPrimaryAction,
  onSaveImage,
  observeVisibility,
}: HistoryCardProps) {
  const t = useT()
  const title = recordTitle(record, t)
  const source = sourceName(record, t)
  const [actionsFocused, setActionsFocused] = useState(false)
  const lensEnabled = isActive || actionsFocused
  const { groupRef: actionsRef, lensRef } = useLensGroup<HTMLDivElement>(lensEnabled)
  const cardRef = useRef<HTMLElement | null>(null)
  const highlightRef = useRef<HTMLSpanElement | null>(null)
  const spotlightFrameRef = useRef(0)
  const spotlightCoordsRef = useRef({ x: 0, y: 0 })
  const [nearViewport, setNearViewport] = useState(true)

  useEffect(() => {
    const card = cardRef.current
    if (!card || !observeVisibility) return
    return observeVisibility(card, setNearViewport)
  }, [observeVisibility])

  useEffect(() => () => window.cancelAnimationFrame(spotlightFrameRef.current), [])

  // The highlight's soft light follows the pointer; written straight to CSS vars so hovering never
  // re-renders. On the highlight itself, not the row: a var on the row restyles everything in it.
  const trackSpotlight = (event: React.MouseEvent<HTMLElement>) => {
    spotlightCoordsRef.current.x = event.clientX
    spotlightCoordsRef.current.y = event.clientY
    if (spotlightFrameRef.current) return
    spotlightFrameRef.current = window.requestAnimationFrame(() => {
      spotlightFrameRef.current = 0
      const card = cardRef.current
      const highlight = highlightRef.current
      if (!card || !highlight) return
      const rect = card.getBoundingClientRect()
      highlight.style.setProperty('--mx', `${Math.round(spotlightCoordsRef.current.x - rect.left)}px`)
      highlight.style.setProperty('--my', `${Math.round(spotlightCoordsRef.current.y - rect.top)}px`)
    })
  }

  const cancelSpotlight = () => {
    if (spotlightFrameRef.current) {
      window.cancelAnimationFrame(spotlightFrameRef.current)
      spotlightFrameRef.current = 0
    }
  }

  // The meteor on the active row's edge picks up the lap where the last row left it. Before paint,
  // so it starts in the same frame as the highlight.
  useLayoutEffect(() => {
    if (isActive && cardRef.current) syncMeteor(cardRef.current)
  }, [isActive])

  return (
    <motion.article
      animate={{ opacity: 1, y: 0, scale: 1 }}
      className="panel-card"
      data-active={isActive}
      data-record-id={record.id}
      initial={{ opacity: 0, y: 8, scale: 0.98 }}
      layout={nearViewport || isActive ? 'position' : false}
      // Re-measured only when the list changes. Without it every re-render (the pointer entering
      // or leaving a row re-renders them all, through AnimatePresence) makes Motion measure every
      // row of the list (LayoutGroup).
      layoutDependency={layoutKey}
      onMouseEnter={() => onActivate(record.id)}
      onMouseLeave={cancelSpotlight}
      onMouseMove={trackSpotlight}
      ref={cardRef}
      // whileTap would make the row a Tab stop of its own (with the browser's focus outline);
      // its main button is the stop.
      tabIndex={-1}
      transition={SPRING_SMOOTH}
      whileTap={{ scale: 0.985 }}
    >
      {/* Fades in under the active row and out of the previous one; a thin edge of drifting colour. */}
      <span aria-hidden="true" className="panel-card-highlight" ref={highlightRef}>
        <span className="panel-card-edge" />
      </span>

      <button
        aria-label={t.card.from(title, source)}
        className="panel-card-main"
        onClick={() => {
          onActivate(record.id)
          onPrimaryAction?.(record.id)
        }}
        type="button"
      >
        <PreviewAvatar record={record} source={source} title={title} />

        <span className="record-copy">
          <span className="record-summary">{title}</span>
          <span className="record-meta">
            <span>{source}</span>
            <span className="meta-dot">·</span>
            <span className="record-time">{timeLabel}</span>
          </span>
        </span>
      </button>

      <div
        className="card-actions magnet-target"
        onBlur={(event) => {
          if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
            setActionsFocused(false)
          }
        }}
        onFocus={() => setActionsFocused(true)}
        ref={actionsRef}
      >
        {/* The active row's capsule of liquid glass, with the same glass and hover magnet as the
            title bar capsules. It fades in on the row; the row that was left drops its own at once. */}
        {isActive ? (
          <div aria-hidden="true" className="card-actions-glass" ref={capsuleRef}>
            <LiquidGlass className="card-actions-liquid is-raised" magnetic />
          </div>
        ) : null}
        {record.type === 'image' && onSaveImage && (
          <button
            aria-label={t.card.saveImage}
            className="action-button"
            data-lens=""
            onClick={() => onSaveImage(record.id)}
            title={t.card.saveImage}
            type="button"
          >
            <DownloadSimple size={15} />
          </button>
        )}
        <button
          aria-label={t.card.copy}
          className="action-button"
          data-lens=""
          onClick={() => onCopy(record.id)}
          title={t.card.copy}
          type="button"
        >
          <Copy size={15} />
        </button>
        {record.type === 'rich_text' && onPlainTextPaste && (
          <button
            aria-label={t.card.pastePlain}
            className="action-button"
            data-lens=""
            onClick={() => onPlainTextPaste(record.id)}
            title={t.card.pastePlain}
            type="button"
          >
            <TextAa size={15} />
          </button>
        )}
        <button
          aria-label={record.pinned ? t.card.unpin : t.card.pin}
          className={`action-button ${record.pinned ? 'is-pinned' : ''}`}
          data-lens=""
          onClick={() => onPinToggle(record.id)}
          title={record.pinned ? t.card.unpin : t.card.pin}
          type="button"
        >
          <PushPin size={15} weight={record.pinned ? 'fill' : 'regular'} />
        </button>
        <button
          aria-label={t.card.delete}
          className="action-button is-danger"
          data-lens=""
          onClick={() => onDelete(record.id)}
          title={t.card.delete}
          type="button"
        >
          <TrashSimple size={15} />
        </button>
        {/* The lens that follows the pointer across the buttons. */}
        {lensEnabled ? <LiquidGlass className="button-lens" ref={lensRef} variant="lens" /> : null}
      </div>
    </motion.article>
  )
})
