import {
  ArrowUp,
  Check,
  ChevronDown,
  ChevronRight,
  CircleExclamationPoint,
  Copy,
  Landmark,
  MapPin,
  SquarePen,
  ThumbsDown,
  ThumbsUp,
  TriangleExclamationPoint,
} from 'lucide-react'
import {
  useEffect,
  useId,
  useRef,
  useState,
  type FocusEvent,
  type KeyboardEvent,
  type ReactNode,
  type SubmitEvent,
} from 'react'

import { useShell } from '../layout/shell.ts'
import { MenuButton } from '../layout/TopBar.tsx'
import {
  ChatRequestError,
  QUESTION_MAX_CHARS,
  RECORD_ID_MAX_CHARS,
  CUT_OFF,
  ask,
  discard,
  documentHref,
  openChat,
  rateAnswer,
  resume,
  startChat,
  type AnswerPart,
  type DocumentSource,
  type LookupSource,
  type Message,
  type OnStep,
  type OpenQuestion,
  type Rating,
  type Source,
} from './api.ts'
import {
  citedSources,
  excerptItems,
  excerptPage,
  groupParts,
  type CitedSource,
  type ExcerptItem,
} from './excerpts.ts'
import {
  languageName,
  lookupNote,
  stepLabel,
  systemName,
  toolName,
  venueNames,
} from './labels.ts'

type Problem =
  | 'load-failed'
  | 'unreachable'
  | 'unavailable'
  | 'busy'
  | 'not-accepted'
  | 'too-much-personal-data'
  | 'venues-changed'
  | 'chat-gone'
  | 'interrupted'
  | 'question-closed'
  | 'question-outdated'
  | 'wrong-id'
  | 'failed'

const PROBLEMS: Record<Problem, string> = {
  'load-failed': 'This chat could not be loaded.',
  unreachable: 'The assistant is not reachable right now. Please try again.',
  unavailable: 'The assistant is unavailable right now. Please try again in a minute.',
  busy: 'A question in this chat is still being answered. Please try again in a moment.',
  'not-accepted': 'The question could not be accepted. Please use plain text.',
  'too-much-personal-data': 'This chat holds too much personal data. Please start a new chat.',
  'venues-changed': 'This chat used venues you no longer have. Please start a new chat.',
  'chat-gone': 'This chat is no longer available. Please start a new chat.',
  interrupted: 'The answer was interrupted. Load the chat again to see where it stands.',
  'question-closed': 'This question was already continued or discarded. Please load the chat again.',
  'question-outdated': 'This question can no longer be continued. Please ask it again.',
  'wrong-id': 'This is not an ID of the kind asked for. Please check it.',
  failed: 'Something went wrong. Please try again.',
}

const NEEDS_RELOAD: ReadonlySet<Problem> = new Set([
  'load-failed',
  'interrupted',
  'question-closed',
])

const NEEDS_NEW_CHAT: ReadonlySet<Problem> = new Set([
  'too-much-personal-data',
  'venues-changed',
  'chat-gone',
])

/** How long the copy button shows that the answer was copied. */
const COPIED_MS = 2000

function problemOf(error: unknown): Problem | 'session-changed' {
  if (!(error instanceof ChatRequestError)) {
    return 'failed'
  }
  switch (error.status) {
    case 0:
      return error.detail === CUT_OFF ? 'interrupted' : 'unreachable'
    case 401:
    case 403: // the session's CSRF token: the user signed in again in another tab
      return 'session-changed'
    case 404:
      return error.detail.includes('open question') ? 'question-closed' : 'chat-gone'
    case 409:
      if (error.detail.includes('venues')) {
        return 'venues-changed'
      }
      return error.detail.includes('continued') ? 'question-outdated' : 'busy'
    case 422:
      if (error.detail.includes('record ID')) {
        return 'wrong-id'
      }
      return error.detail.includes('personal data') ? 'too-much-personal-data' : 'not-accepted'
    case 502:
    case 503:
    case 504:
      return error.detail.includes('restarting') ? 'interrupted' : 'unavailable'
    default:
      return 'failed'
  }
}

interface Pending {
  readonly question: string
  readonly since: number
  /** The step the back end last reported; null before the first. */
  readonly step: string | null
}

interface ChatProps {
  /** The chat to show, or null for a new one, started by its first question. */
  readonly chatId: string | null
  readonly csrfToken: string
  /** The user's venues; an admin may choose some of them for a new chat (ADR-0023). */
  readonly venues: readonly string[]
  readonly canChooseVenues: boolean
  /** The question a new chat starts with, carried over from a chat that could not go on. */
  readonly initialDraft?: string
  /** Called when the back end no longer accepts the session; must keep its identity. */
  readonly onSessionChanged: () => void
  /** Called when a chat was started or asked in, so its address and the chat list follow. */
  readonly onChatSaved: (id: string) => void
  /** Called to leave a chat that cannot go on for a new one, with the unsent question. */
  readonly onStartOver: (draft: string) => void
}

/**
 * One chat. It is shown again from the start when another chat opens: the app gives each
 * opened chat its own instance, so nothing of one chat, not even a late answer, reaches another.
 */
export function Chat({
  chatId,
  csrfToken,
  venues,
  canChooseVenues,
  initialDraft = '',
  onSessionChanged,
  onChatSaved,
  onStartOver,
}: ChatProps) {
  const { narrow, newChat } = useShell()
  const [opened, setOpened] = useState(chatId)
  const [id, setId] = useState<string | null>(chatId)
  const [chatVenues, setChatVenues] = useState<readonly string[] | null>(null)
  const [chosen, setChosen] = useState<ReadonlySet<string>>(() => new Set(venues))
  const [messages, setMessages] = useState<readonly Message[]>([])
  const [openQuestion, setOpenQuestion] = useState<OpenQuestion | null>(null)
  const [loading, setLoading] = useState(chatId !== null)
  const [reload, setReload] = useState(0)
  const [draft, setDraft] = useState(initialDraft)
  const [pending, setPending] = useState<Pending | null>(null)
  const [now, setNow] = useState(0)
  const [problem, setProblem] = useState<Problem | null>(null)
  const end = useRef<HTMLDivElement>(null)
  const box = useRef<HTMLTextAreaElement>(null)
  const shown = useRef(true)

  useEffect(() => {
    shown.current = true
    return () => {
      shown.current = false
    }
  }, [])

  useEffect(() => {
    if (opened === null) {
      return
    }
    const controller = new AbortController()
    openChat(opened, controller.signal).then(
      (chat) => {
        if (!controller.signal.aborted) {
          setChatVenues(chat.venues)
          setMessages(chat.messages)
          setOpenQuestion(chat.openQuestion)
          // A question sent before the chat was loaded again is no draft once it is in the chat.
          const last = (chat.openQuestion ?? chat.messages.at(-1))?.question
          setDraft((before) => (before === last ? '' : before))
          setLoading(false)
        }
      },
      (error: unknown) => {
        if (!controller.signal.aborted) {
          const found = problemOf(error)
          if (found === 'session-changed') {
            onSessionChanged()
            return
          }
          setProblem(found === 'chat-gone' || found === 'venues-changed' ? found : 'load-failed')
          setLoading(false)
        }
      },
    )
    return () => {
      controller.abort()
    }
  }, [opened, reload, onSessionChanged])

  useEffect(() => {
    if (pending === null) {
      return
    }
    const timer = window.setInterval(() => {
      setNow(Date.now())
    }, 1000)
    return () => {
      window.clearInterval(timer)
    }
  }, [pending])

  useEffect(() => {
    end.current?.scrollIntoView({ block: 'nearest' })
  }, [messages, pending, openQuestion])

  // Only a new chat chooses its venues, and only an admin with more than one (ADR-0023).
  const choosing = canChooseVenues && id === null && venues.length > 1
  const picked = venues.filter((venue) => chosen.has(venue))

  async function startedChat(): Promise<string> {
    if (id !== null) {
      return id
    }
    const started = await startChat(csrfToken, choosing ? picked : undefined)
    setId(started)
    setChatVenues(choosing ? picked : venues)
    if (shown.current) {
      onChatSaved(started)
    }
    return started
  }

  /** Shows a question while ``answering`` gets its answer, whether new or continued. */
  async function follow(
    question: string,
    answering: (chat: string, onStep: OnStep) => Promise<Message | OpenQuestion>,
  ) {
    setPending({ question, since: Date.now(), step: null })
    setOpenQuestion(null) // a new question replaces an interrupted one
    setProblem(null)
    setDraft('')
    try {
      const current = await startedChat()
      const reply = await answering(current, (step) => {
        setPending((before) => before && { ...before, step })
      })
      if ('asks' in reply) {
        setOpenQuestion(reply)
        return
      }
      setMessages((before) => [...before, reply])
      if (shown.current) {
        onChatSaved(current)
      }
    } catch (error) {
      const found = problemOf(error)
      if (found === 'session-changed') {
        if (shown.current) {
          onSessionChanged()
        }
        return
      }
      setProblem(found)
      if (found === 'wrong-id') {
        setOpenQuestion(openQuestion) // it still waits
      } else {
        setDraft(question) // the question stays, so it can be sent again
      }
    } finally {
      setPending(null)
    }
  }

  function submit(event?: SubmitEvent<HTMLFormElement>) {
    event?.preventDefault()
    const question = draft.trim()
    if (question !== '' && pending === null && (!choosing || picked.length > 0)) {
      void follow(question, (chat, onStep) => ask(chat, question, csrfToken, onStep))
    }
  }

  function goOn(question: OpenQuestion, recordId: string | null) {
    void follow(question.question, (chat, onStep) =>
      resume(chat, question.id, recordId, csrfToken, onStep),
    )
  }

  async function giveUp(question: OpenQuestion) {
    setOpenQuestion(null)
    setProblem(null)
    box.current?.focus()
    try {
      if (id !== null) {
        await discard(id, question.id, csrfToken)
      }
    } catch (error) {
      const found = problemOf(error)
      if (found === 'session-changed') {
        sessionChanged()
      } else if (found !== 'question-closed') {
        setOpenQuestion(question)
        setProblem(found)
      }
    }
  }

  function submitOnEnter(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault()
      submit()
    }
  }

  function toggle(venue: string) {
    setChosen((before) => {
      const next = new Set(before)
      if (!next.delete(venue)) {
        next.add(venue)
      }
      return next
    })
  }

  function loadAgain() {
    setProblem(null)
    setLoading(true)
    setOpened(id)
    setReload((count) => count + 1)
  }

  function rated(messageId: string, rating: Rating | null) {
    setMessages((before) =>
      before.map((message) => (message.id === messageId ? { ...message, rating } : message)),
    )
  }

  function sessionChanged() {
    if (shown.current) {
      onSessionChanged()
    }
  }

  const seconds = pending === null ? 0 : Math.max(0, Math.floor((now - pending.since) / 1000))
  const noVenueChosen = choosing && picked.length === 0
  const title =
    messages[0]?.question ??
    pending?.question ??
    openQuestion?.question ??
    (opened === null ? 'New chat' : 'Chat')
  const searched = chatVenues ?? (opened === null ? venues : null)

  return (
    <div className="chat">
      <header className="topbar">
        <MenuButton />
        <h1 className="topbar__title">{title}</h1>
        {!narrow && <span className="spacer" />}
        {!narrow && !choosing && searched !== null && (
          <p className="venue-chip">
            <MapPin size={14} aria-hidden />
            <span className="sr-only">This chat searches: </span>
            {venueNames(searched)}
          </p>
        )}
        {narrow && newChat !== null && (
          <button
            type="button"
            className="icon-button icon-button--large"
            aria-label="New chat"
            data-tip="New chat"
            data-tip-align="end"
            onClick={newChat}
          >
            <SquarePen size={20} aria-hidden />
          </button>
        )}
      </header>
      <div className="chat__scroll">
        <div className="chat__column">
          {loading ? (
            <p className="app__muted">Loading the chat…</p>
          ) : (
            <div role="log" aria-label="Conversation">
              {messages.length === 0 && !pending && !openQuestion && !problem && (
                <div className="chat__intro">
                  <span className="brand-mark brand-mark--large" aria-hidden="true">
                    <Landmark size={22} />
                  </span>
                  <p>
                    Ask about the exhibits, transports and handling documents of your venues. Under
                    every part of an answer you see the source text it comes from.
                  </p>
                </div>
              )}
              <ol className="chat__messages">
                {messages.map((message) => (
                  <MessageItem key={message.id} message={message}>
                    {message.outcome === 'answered' && id !== null && (
                      <AnswerActions
                        chatId={id}
                        message={message}
                        csrfToken={csrfToken}
                        onRated={rated}
                        onSessionChanged={sessionChanged}
                      />
                    )}
                  </MessageItem>
                ))}
                {pending !== null && (
                  <li className="message">
                    <p className="bubble">{pending.question}</p>
                    <Reply>
                      <p className="reply__waiting">
                        <span role="status">{stepLabel(pending.step)}</span>{' '}
                        <span aria-hidden="true">{seconds} s</span>
                      </p>
                    </Reply>
                  </li>
                )}
                {openQuestion !== null && (
                  <li className="message">
                    <p className="bubble">{openQuestion.question}</p>
                    <Reply>
                      {openQuestion.asks === null ? (
                        <>
                          <p className="reply__text reply__text--none">
                            This question was interrupted before it was answered.
                          </p>
                          <div className="reply__choices">
                            <button
                              type="button"
                              className="button button--small"
                              onClick={() => {
                                goOn(openQuestion, null)
                              }}
                            >
                              Continue
                            </button>
                            <button
                              type="button"
                              className="button button--secondary button--small"
                              onClick={() => {
                                void giveUp(openQuestion)
                              }}
                            >
                              Discard
                            </button>
                          </div>
                        </>
                      ) : (
                        <IdForm
                          asks={openQuestion.asks}
                          onReply={(recordId) => {
                            goOn(openQuestion, recordId)
                          }}
                        />
                      )}
                    </Reply>
                  </li>
                )}
              </ol>
            </div>
          )}
          {problem !== null && (
            <div className="app__alert" role="alert">
              <CircleExclamationPoint size={16} aria-hidden />
              <p>{PROBLEMS[problem]}</p>
              {NEEDS_RELOAD.has(problem) && (
                <button
                  type="button"
                  className="button button--secondary button--small"
                  onClick={loadAgain}
                >
                  {problem === 'load-failed' ? 'Try again' : 'Load again'}
                </button>
              )}
              {NEEDS_NEW_CHAT.has(problem) && (
                <button
                  type="button"
                  className="button button--secondary button--small"
                  onClick={() => {
                    onStartOver(draft)
                  }}
                >
                  Start a new chat
                </button>
              )}
            </div>
          )}
          <div ref={end} />
        </div>
      </div>
      <div className="composer-dock">
        <div className="composer-dock__inner">
          <form className="composer" onSubmit={submit}>
            <label className="sr-only" htmlFor="question">
              Your question
            </label>
            <textarea
              ref={box}
              id="question"
              className="composer__input"
              rows={narrow ? 1 : 2}
              maxLength={QUESTION_MAX_CHARS}
              value={draft}
              disabled={pending !== null || loading}
              placeholder={
                narrow
                  ? 'Ask about your venues…'
                  : 'Ask about your venues, e.g. How long may a crate wait in the loading bay after delivery?'
              }
              onChange={(event) => {
                setDraft(event.target.value)
              }}
              onKeyDown={submitOnEnter}
            />
            <div className="composer__bar">
              {choosing && (
                <VenueMenu
                  venues={venues}
                  chosen={chosen}
                  disabled={pending !== null}
                  onToggle={toggle}
                />
              )}
              <span className="composer__hint">Enter to send · Shift + Enter for a new line</span>
              <span className="composer__count">
                {draft.length} / {QUESTION_MAX_CHARS}
              </span>
              <button
                type="submit"
                className="send"
                aria-label="Send"
                data-tip="Send"
                data-tip-side="top"
                data-tip-align="end"
                disabled={pending !== null || loading || draft.trim() === '' || noVenueChosen}
              >
                <ArrowUp size={narrow ? 20 : 18} aria-hidden />
              </button>
            </div>
          </form>
          <p className="composer-note">
            {narrow
              ? 'Answers come only from your venues’ approved documents and records.'
              : 'Answers come only from the approved handling documents and records of your venues.'}
          </p>
        </div>
      </div>
    </div>
  )
}

/**
 * The venues a new chat searches, chosen by an admin under the question box (ADR-0023,
 * ADR-0024). The chat keeps them once its first question is sent.
 */
function VenueMenu({
  venues,
  chosen,
  disabled,
  onToggle,
}: {
  readonly venues: readonly string[]
  readonly chosen: ReadonlySet<string>
  readonly disabled: boolean
  readonly onToggle: (venue: string) => void
}) {
  const [open, setOpen] = useState(false)
  const root = useRef<HTMLDivElement>(null)
  const button = useRef<HTMLButtonElement>(null)
  const panelId = useId()
  const titleId = useId()
  const expanded = open && !disabled
  const picked = venues.filter((venue) => chosen.has(venue))
  const summary =
    picked.length === venues.length ? 'All' : picked.length === 0 ? 'none' : picked.join(', ')

  // An open menu closes on Escape, which gives focus back to its button, or on a click outside.
  useEffect(() => {
    if (!expanded) {
      return
    }
    function closeOnClickOutside(event: PointerEvent) {
      if (event.target instanceof Node && root.current?.contains(event.target) !== true) {
        setOpen(false)
      }
    }
    function closeOnEscape(event: globalThis.KeyboardEvent) {
      if (event.key === 'Escape') {
        setOpen(false)
        button.current?.focus()
      }
    }
    document.addEventListener('pointerdown', closeOnClickOutside)
    document.addEventListener('keydown', closeOnEscape)
    return () => {
      document.removeEventListener('pointerdown', closeOnClickOutside)
      document.removeEventListener('keydown', closeOnEscape)
    }
  }, [expanded])

  // Focus that moves on past the menu closes it too.
  function closeOnFocusAway(event: FocusEvent<HTMLDivElement>) {
    const next = event.relatedTarget
    if (next instanceof Node && root.current?.contains(next) !== true) {
      setOpen(false)
    }
  }

  return (
    <div className="venue-menu" ref={root} onBlur={closeOnFocusAway}>
      <button
        ref={button}
        type="button"
        className={picked.length === 0 ? 'venue-pill venue-pill--none' : 'venue-pill'}
        aria-expanded={expanded}
        aria-controls={panelId}
        disabled={disabled}
        data-tip={expanded ? undefined : 'Select venues'}
        data-tip-side="top"
        onClick={() => {
          setOpen((before) => !before)
        }}
      >
        <MapPin size={15} aria-hidden />
        Venues: {summary}
        <ChevronDown size={14} aria-hidden />
      </button>
      <div
        id={panelId}
        className="venue-menu__panel"
        role="group"
        aria-labelledby={titleId}
        hidden={!expanded}
      >
        <p id={titleId} className="venue-menu__title">
          Venues this chat searches
        </p>
        <p className="venue-menu__note">
          Choose some to see what their users see. The chat keeps them.
        </p>
        <div className="venue-menu__options">
          {venues.map((venue) => (
            <label key={venue} className="venue-menu__option">
              <input
                type="checkbox"
                checked={chosen.has(venue)}
                onChange={() => {
                  onToggle(venue)
                }}
              />
              Venue {venue}
            </label>
          ))}
        </div>
        {picked.length === 0 && (
          <p className="venue-menu__warning" role="status">
            Choose at least one venue.
          </p>
        )}
      </div>
    </div>
  )
}

/** The assistant's side of an exchange: its mark, its name for screen readers, the reply. */
function Reply({ children }: { readonly children: ReactNode }) {
  return (
    <div className="reply">
      <div className="reply__head">
        <span className="reply__avatar" aria-hidden="true">
          <Landmark size={16} />
        </span>
        <span className="reply__who">Assistant</span>
      </div>
      <div className="reply__body">{children}</div>
    </div>
  )
}

/** Asks for the ID of the record a question is about; the back end checks what is typed. */
function IdForm({
  asks,
  onReply,
}: {
  readonly asks: string
  readonly onReply: (recordId: string | null) => void
}) {
  const [recordId, setRecordId] = useState('')
  const input = useRef<HTMLInputElement>(null)
  const textId = useId()

  useEffect(() => {
    input.current?.focus()
  }, [])

  return (
    <>
      <p id={textId} className="reply__text">
        {asks}
      </p>
      <form
        className="reply__choices"
        onSubmit={(event) => {
          event.preventDefault()
          if (recordId.trim() !== '') {
            onReply(recordId)
          }
        }}
      >
        <input
          ref={input}
          className="reply__id"
          aria-label="Record ID"
          aria-describedby={textId}
          autoComplete="off"
          maxLength={RECORD_ID_MAX_CHARS}
          value={recordId}
          onChange={(event) => {
            setRecordId(event.target.value)
          }}
        />
        <button type="submit" className="button button--small">
          Send ID
        </button>
        <button
          type="button"
          className="button button--secondary button--small"
          onClick={() => {
            onReply(null)
          }}
        >
          Go on without it
        </button>
      </form>
    </>
  )
}

function MessageItem({
  message,
  children,
}: {
  readonly message: Message
  readonly children: ReactNode
}) {
  const answered = message.outcome === 'answered'
  return (
    <li className="message">
      <p className="bubble">{message.question}</p>
      <Reply>
        {answered && message.parts.length > 0 ? (
          <Answer parts={message.parts} sources={message.sources} />
        ) : (
          <p className={answered ? 'reply__text' : 'reply__text reply__text--none'}>
            {message.answer}
          </p>
        )}
        {children}
      </Reply>
    </li>
  )
}

/** The answer as copied: its parts without their citations. */
function answerText(message: Message): string {
  return message.parts.length > 0
    ? message.parts.map((part) => part.text).join('\n\n')
    : message.answer
}

/**
 * Copy an answer, or rate it as helpful or not (ADR-0024). A rating shows at once and is taken
 * back if the back end does not save it; pressing the same thumb again takes it back.
 */
function AnswerActions({
  chatId,
  message,
  csrfToken,
  onRated,
  onSessionChanged,
}: {
  readonly chatId: string
  readonly message: Message
  readonly csrfToken: string
  readonly onRated: (messageId: string, rating: Rating | null) => void
  readonly onSessionChanged: () => void
}) {
  const [copied, setCopied] = useState(false)
  const [status, setStatus] = useState<{ readonly text: string; readonly problem: boolean }>({
    text: '',
    problem: false,
  })
  const saving = useRef(false)

  useEffect(() => {
    if (!copied) {
      return
    }
    const timer = window.setTimeout(() => {
      setCopied(false)
    }, COPIED_MS)
    return () => {
      window.clearTimeout(timer)
    }
  }, [copied])

  async function copy() {
    try {
      await navigator.clipboard.writeText(answerText(message))
      setCopied(true)
      setStatus({ text: 'Answer copied.', problem: false })
    } catch {
      setStatus({ text: 'The answer could not be copied.', problem: true })
    }
  }

  async function rate(thumb: Rating) {
    if (saving.current) {
      return
    }
    saving.current = true
    const before = message.rating
    const rating = before === thumb ? null : thumb
    setStatus({ text: '', problem: false })
    onRated(message.id, rating)
    try {
      await rateAnswer(chatId, message.id, rating, csrfToken)
    } catch (error) {
      onRated(message.id, before)
      if (error instanceof ChatRequestError && (error.status === 401 || error.status === 403)) {
        onSessionChanged()
        return
      }
      setStatus({ text: 'Your rating could not be saved.', problem: true })
    } finally {
      saving.current = false
    }
  }

  return (
    <div className="answer-actions">
      <button
        type="button"
        className="icon-button"
        aria-label="Copy answer"
        data-tip={copied ? 'Copied' : 'Copy answer'}
        onClick={() => {
          void copy()
        }}
      >
        {copied ? <Check size={16} aria-hidden /> : <Copy size={16} aria-hidden />}
      </button>
      <button
        type="button"
        className="icon-button"
        aria-label="Good answer"
        aria-pressed={message.rating === 'up'}
        data-tip="Good answer"
        onClick={() => {
          void rate('up')
        }}
      >
        <ThumbsUp size={16} aria-hidden />
      </button>
      <button
        type="button"
        className="icon-button"
        aria-label="Bad answer"
        aria-pressed={message.rating === 'down'}
        data-tip="Bad answer"
        onClick={() => {
          void rate('down')
        }}
      >
        <ThumbsDown size={16} aria-hidden />
      </button>
      <span className={status.problem ? 'answer-actions__problem' : 'sr-only'} role="status">
        {status.text}
      </span>
    </div>
  )
}

interface ShownPart {
  readonly part: AnswerPart
  readonly cited: readonly (CitedSource & { readonly repeated: boolean })[]
}

/**
 * Each group of parts with its sources (ADR-0021). Sentences already shown in an excerpt above
 * are only named again.
 */
function shownParts(parts: readonly AnswerPart[], sources: readonly Source[]): ShownPart[] {
  const shown = new Set<string>()
  return groupParts(parts).map((part) => ({
    part,
    cited: citedSources(part, sources).map((cited) => {
      const { sentenceIds } = cited
      const repeated = sentenceIds.length > 0 && sentenceIds.every((id) => shown.has(id))
      sentenceIds.forEach((id) => shown.add(id))
      return { ...cited, repeated }
    }),
  }))
}

function Answer({
  parts,
  sources,
}: {
  readonly parts: readonly AnswerPart[]
  readonly sources: readonly Source[]
}) {
  return (
    <div className="answer">
      {shownParts(parts, sources).map(({ part, cited }, index) => (
        // Parts never move: an answer is fixed once stored, so the index is a stable key.
        <div className="answer__part" key={index}>
          <p className="reply__text">{part.text}</p>
          {cited.length > 0 && (
            <ul className="answer__sources" aria-label="Sources of this part">
              {cited.map(({ source, sentenceIds, repeated }) => (
                <li key={source.id}>
                  <CitedSourceView source={source} sentenceIds={sentenceIds} repeated={repeated} />
                </li>
              ))}
            </ul>
          )}
        </div>
      ))}
    </div>
  )
}

function CitedSourceView({
  source,
  sentenceIds,
  repeated,
}: {
  readonly source: Source
  readonly sentenceIds: readonly string[]
  readonly repeated: boolean
}) {
  if (source.kind === 'lookup') {
    return <LookupLine source={source} />
  }
  const items = excerptItems(source, sentenceIds)
  if (!repeated && items.length > 0) {
    return <Excerpt source={source} items={items} />
  }
  return <DocumentLine source={source} page={excerptPage(items)} repeated={repeated} />
}

function pagesOf(pages: readonly [number, number] | null): string {
  if (pages === null) {
    return ''
  }
  const [first, last] = pages
  return first === last ? `page ${String(first)}` : `pages ${String(first)}–${String(last)}`
}

/** Marks a document that holds text flagged for review, such as an instruction or a link. */
function Flag() {
  return (
    <span className="flag">
      <TriangleExclamationPoint size={12} aria-hidden />
      flagged for review
    </span>
  )
}

interface CaptionItem {
  readonly key: string
  readonly node: ReactNode
}

/** The exact source text: cited sentences marked, their neighbours for context. */
function Excerpt({
  source,
  items,
}: {
  readonly source: DocumentSource
  readonly items: readonly ExcerptItem[]
}) {
  const page = excerptPage(items)
  const href = documentHref(source, page)
  const caption: CaptionItem[] = [{ key: 'title', node: source.title }]
  if (page !== undefined) {
    caption.push({ key: 'page', node: `page ${String(page)}` })
  }
  if (source.language !== null) {
    caption.push({ key: 'language', node: `${languageName(source.language)} original` })
  }
  if (href !== null) {
    const label = `Open ${source.title}${page === undefined ? '' : `, page ${String(page)}`} (PDF)`
    caption.push({
      key: 'link',
      node: (
        <a href={href} target="_blank" rel="noopener noreferrer" aria-label={label}>
          Open PDF
        </a>
      ),
    })
  }
  return (
    <details open className="excerpt">
      <summary className="excerpt__toggle">
        <ChevronRight size={14} className="excerpt__chevron" aria-hidden />
        Original source text
      </summary>
      <figure className="excerpt__body">
        <blockquote className="excerpt__quote" lang={source.language ?? undefined}>
          {items.map((item, index) => {
            const space = index > 0 ? ' ' : ''
            if (item.kind === 'gap') {
              return (
                <span key={item.key} aria-label="sentences left out">
                  {space}…
                </span>
              )
            }
            const { sentence, cited } = item
            return cited ? (
              <span key={sentence.id}>
                {space}
                <mark className="excerpt__cited">{sentence.text}</mark>
              </span>
            ) : (
              <span key={sentence.id}>
                {space}
                {sentence.text}
              </span>
            )
          })}
        </blockquote>
        <figcaption className="excerpt__caption">
          {caption.map(({ key, node }, index) => (
            <span key={key}>
              {index > 0 && <span aria-hidden="true"> · </span>}
              {node}
            </span>
          ))}
          {source.flagged && (
            <>
              {' '}
              <Flag />
            </>
          )}
        </figcaption>
      </figure>
    </details>
  )
}

/** A cited document without an excerpt: older answers, or one already shown above. */
function DocumentLine({
  source,
  page,
  repeated,
}: {
  readonly source: DocumentSource
  readonly page: number | undefined
  readonly repeated: boolean
}) {
  const href = documentHref(source, page)
  const pages = page === undefined ? pagesOf(source.pages) : `page ${String(page)}`
  return (
    <p className="source-line">
      {repeated && <span className="app__muted">Same excerpt as above:</span>}
      {href === null ? (
        <span>{source.title}</span>
      ) : (
        <a href={href} target="_blank" rel="noopener noreferrer">
          {source.title}
        </a>
      )}
      {pages !== '' && <span className="app__muted">{pages}</span>}
      {source.flagged && <Flag />}
    </p>
  )
}

function LookupLine({ source }: { readonly source: LookupSource }) {
  const records = source.records
    .map((record) => `${systemName(record.system)} ${record.recordId}`)
    .join(', ')
  const note = lookupNote(source.outcome)
  return (
    <p className="source-line">
      <span>
        {toolName(source.tool)}
        {records !== '' && `: ${records}`}
      </span>
      {note !== null && <span className="app__muted">{note}</span>}
    </p>
  )
}
