import {useEffect, useMemo, useState} from "react"
import {Box, Button, IconButton, Menu, MenuItem, Tooltip} from "@mui/material"

const ICONS = {
  success: "check_circle",
  failed: "error",
  denied: "block",
  running: "progress_activity",
  pending: "progress_activity",
  stopped: "error",
}

const NOTICE_ICONS = {info: "filter_alt", warning: "lock", error: "error_outline"}

const CSS = `
:host { width: 100%; }
.fd-icon { font-family: 'Material Icons', 'Material Symbols Outlined'; font-weight: normal; font-style: normal;
  line-height: 1; letter-spacing: normal; text-transform: none; white-space: nowrap; direction: ltr;
  font-feature-settings: 'liga'; -webkit-font-feature-settings: 'liga'; -webkit-font-smoothing: antialiased; }
.fd-what-i-did { width: 100%; box-sizing: border-box; }
.fd-what-i-did.open { border: 1px solid var(--mui-palette-divider); border-radius: var(--fd-radius-md, 8px);
  padding: var(--fd-space-2, 4px) var(--fd-space-4, 12px) var(--fd-space-3, 8px) var(--fd-space-3, 8px); }
.fd-what-i-did-head { display: flex; align-items: center; min-width: 0; }
.fd-what-i-did-summary .MuiButton-root { text-transform: none; font-weight: 400; justify-content: flex-start;
  color: var(--mui-palette-text-secondary); padding-left: 4px; padding-right: 4px; min-width: 0; text-align: left; }
.fd-what-i-did-summary .MuiButton-startIcon .fd-icon { font-size: 1.25rem; }
.fd-what-i-did-summary.success .MuiButton-startIcon { color: var(--mui-palette-success-main); }
.fd-what-i-did-summary.failed .MuiButton-startIcon { color: var(--mui-palette-error-main); }
.fd-what-i-did-summary.stopped .MuiButton-startIcon { color: var(--mui-palette-text-secondary); }
.fd-what-i-did-summary.running .MuiButton-startIcon { color: var(--mui-palette-primary-main); }
.fd-what-i-did-summary.running .MuiButton-startIcon .fd-icon,
.fd-step-icon.running, .fd-step-icon.pending { animation: fd-spin 1.2s linear infinite; }
@keyframes fd-spin { to { transform: rotate(360deg); } }
.fd-what-i-did-failed { color: var(--mui-palette-error-main); white-space: nowrap; font-size: 0.875rem; margin-left: 4px; }
.fd-time { font-variant-numeric: tabular-nums; }
.fd-step { display: grid; grid-template-columns: 24px 1fr auto; column-gap: 8px; align-items: start;
  padding: var(--fd-space-2, 4px) 0; font-size: 0.875rem; color: var(--mui-palette-text-primary); }
.fd-step-icon { font-size: 1.25rem; line-height: 20px; display: inline-block; }
.fd-step-icon.success { color: var(--mui-palette-success-main); }
.fd-step-icon.failed, .fd-step-icon.denied { color: var(--mui-palette-error-main); }
.fd-step-icon.stopped { color: var(--mui-palette-text-secondary); }
.fd-step-icon.running, .fd-step-icon.pending { color: var(--mui-palette-primary-main); }
.fd-step-title { font-weight: 500; }
.fd-step.running .fd-step-title { color: var(--mui-palette-primary-main); }
.fd-step.failed .fd-step-title { color: var(--mui-palette-error-main); }
.fd-step-detail { color: var(--mui-palette-text-secondary); font-size: 0.8125rem; margin-top: 2px; overflow-wrap: anywhere; }
.fd-step-error { color: var(--mui-palette-error-main); font-size: 0.8125rem; margin-top: 2px; white-space: pre-line; }
.fd-step-approval { font-size: 0.8125rem; color: var(--mui-palette-success-main); }
.fd-step-approval.denied { color: var(--mui-palette-error-main); }
.fd-step-time { color: var(--mui-palette-text-secondary); font-size: 0.8125rem; white-space: nowrap; }
.fd-step-sql { grid-column: 2 / 4; position: relative; margin: var(--fd-space-3, 8px) 0 0; }
.fd-step-sql pre { margin: 0; padding: var(--fd-space-3, 8px) calc(var(--fd-space-7, 32px) + var(--fd-space-2, 4px)) var(--fd-space-3, 8px) var(--fd-space-4, 12px);
  border-radius: var(--fd-radius-sm, 4px); background: var(--mui-palette-action-hover);
  font-size: 0.8125rem; white-space: pre-wrap; overflow-x: auto; }
.fd-copy { position: absolute; top: 2px; right: 2px; }
.fd-step-sql-links { display: flex; flex-wrap: wrap; margin-left: 32px; }
.fd-what-i-did-foot { display: flex; align-items: center; gap: 4px; margin: 4px 0 0 32px; flex-wrap: wrap; }
.fd-model-label { color: var(--mui-palette-text-secondary); font-size: 0.75rem; margin-right: auto; }
.fd-text-button.MuiButton-root { text-transform: none; }
.fd-model-call-list { font-size: 0.8125rem; color: var(--mui-palette-text-secondary); padding: 4px 0 4px 32px; }
.fd-model-call-list div { padding: 2px 0; font-variant-numeric: tabular-nums; }
.fd-chat-notice { display: flex; gap: 12px; border-radius: var(--fd-radius-md, 8px); padding: 12px 16px; box-sizing: border-box; width: 100%; margin: 8px 0; }
.fd-chat-notice.info { background: color-mix(in srgb, var(--mui-palette-primary-main) 9%, transparent); }
.fd-chat-notice.warning { background: color-mix(in srgb, var(--mui-palette-warning-main) 14%, transparent); }
.fd-chat-notice.error { background: color-mix(in srgb, var(--mui-palette-error-main) 10%, transparent); }
.fd-notice-icon { font-size: 1.5rem; }
.fd-chat-notice.info .fd-notice-icon { color: var(--mui-palette-primary-main); }
.fd-chat-notice.warning .fd-notice-icon { color: var(--mui-palette-warning-dark); }
.fd-chat-notice.error .fd-notice-icon { color: var(--mui-palette-error-main); }
.fd-notice-body { flex: 1 1 auto; min-width: 0; }
.fd-notice-title { font-weight: 500; font-size: 0.875rem; line-height: 1.57; color: var(--mui-palette-text-primary); }
.fd-notice-text { font-size: 0.875rem; line-height: 1.43; color: var(--mui-palette-text-primary); }
.fd-notice-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: var(--fd-space-3, 8px); }
.fd-notice-details { position: relative; margin-top: 8px; }
.fd-notice-details pre { margin: 0; padding-right: calc(var(--fd-space-7, 32px) + var(--fd-space-2, 4px)); white-space: pre-wrap; overflow-wrap: anywhere; font-family: monospace;
  font-size: var(--fd-text-md, 0.8125rem); color: var(--mui-palette-text-secondary); }
.fd-answer-placeholder { margin-top: 12px; border: 1.5px dashed var(--mui-palette-divider); border-radius: var(--fd-radius-md, 8px);
  padding: var(--fd-space-4, 12px) var(--fd-space-5, 16px) var(--fd-space-5, 16px); }
.fd-placeholder-note { display: flex; align-items: center; gap: 8px; color: var(--mui-palette-text-secondary); font-size: 0.875rem; }
.fd-placeholder-note .fd-icon { font-size: 1.25rem; padding: 4px; border-radius: var(--fd-radius-sm, 4px); background: var(--mui-palette-action-hover); }
.fd-dots i { display: inline-block; width: 5px; height: 5px; margin-left: var(--fd-space-2, 4px); border-radius: 50%;
  background: var(--mui-palette-text-secondary); animation: fd-dot 1.2s infinite ease-in-out; }
.fd-dots i:nth-child(2) { animation-delay: 0.2s; } .fd-dots i:nth-child(3) { animation-delay: 0.4s; }
@keyframes fd-dot { 0%, 80%, 100% { opacity: 0.3; } 40% { opacity: 1; } }
.fd-placeholder-bars { display: flex; align-items: flex-end; gap: var(--fd-space-4, 12px); height: 130px; margin-top: var(--fd-space-4, 12px);
  border-bottom: 1px solid var(--mui-palette-divider); }
.fd-placeholder-bars i { flex: 1; border-radius: var(--fd-radius-sm, 4px) var(--fd-radius-sm, 4px) 0 0; background: var(--mui-palette-action-hover); }
`

const BARS = [90, 38, 34, 28, 24, 20, 16, 12]

function Icon({name, className = ""}) {
  return <span className={`fd-icon ${className}`} aria-hidden="true">{name}</span>
}

function formatDuration(seconds) {
  if (seconds === null || seconds === undefined || seconds < 0) {
    return ""
  }
  if (seconds < 1) {
    return `${Math.round(seconds * 1000)} ms`
  }
  if (seconds < 60) {
    return `${seconds.toFixed(1)} s`
  }
  const total = Math.round(seconds)
  const minutes = Math.floor(total / 60)
  const rest = total % 60
  return rest ? `${minutes} min ${rest} s` : `${minutes} min`
}

// How far the server's clock is ahead of the browser's, in seconds.
function useOffset(clock) {
  return useMemo(() => (clock ? clock - Date.now() / 1000 : 0), [clock])
}

// The server's time now, ticking in the browser while *active*. Only the
// component that shows a time uses it, so a tick re-renders just that span.
function useServerNow(offset, active) {
  const [now, setNow] = useState(() => Date.now() / 1000)
  useEffect(() => {
    if (!active) {
      return undefined
    }
    setNow(Date.now() / 1000)
    const timer = setInterval(() => setNow(Date.now() / 1000), 100)
    return () => clearInterval(timer)
  }, [active])
  return now + offset
}

function Elapsed({item, offset, active, className, prefix = "", always = false}) {
  const now = useServerNow(offset, active && (item.seconds === null || item.seconds === undefined))
  const text = formatDuration(elapsed(item, now))
  if (!text && !always) {
    return null
  }
  return <span className={className}>{text ? `${prefix}${text}` : ""}</span>
}

function elapsed(item, now) {
  if (item.seconds !== null && item.seconds !== undefined) {
    return item.seconds
  }
  if (item.started !== null && item.started !== undefined) {
    return Math.max(0, now - item.started)
  }
  return null
}

function CopyButton({text, label}) {
  const [copied, setCopied] = useState(false)
  const copy = () => {
    navigator.clipboard?.writeText(text).then(() => {
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    }, () => {})
  }
  return (
    <Tooltip title={copied ? "Copied" : label}>
      <IconButton className="fd-copy" size="small" aria-label={label} onClick={copy}>
        <Icon name={copied ? "check" : "content_copy"}/>
      </IconButton>
    </Tooltip>
  )
}

function Step({step, offset, active}) {
  const running = step.status === "running" || step.status === "pending"
  const label = step.detail ? `${step.title}. ${step.detail}` : step.title
  return (
    <div className={`fd-step ${step.status}`} role="listitem" aria-label={label}>
      <Icon name={ICONS[step.status] || ICONS.running} className={`fd-step-icon ${step.status}`}/>
      <div>
        <div className="fd-step-title">{step.title}</div>
        {step.detail ? <div className="fd-step-detail">{step.detail}</div> : null}
        {step.error ? <div className="fd-step-error">{step.error}</div> : null}
        {step.approval ? <div className={`fd-step-approval ${step.status}`}>{step.approval}</div> : null}
      </div>
      <Elapsed item={step} offset={offset} active={active} className="fd-step-time fd-time" always/>
      {running && step.sql ? (
        <div className="fd-step-sql">
          <pre>{step.sql}</pre>
          <CopyButton text={step.sql} label="Copy the SQL"/>
        </div>
      ) : null}
    </div>
  )
}

function NoticeAction({action, onClick}) {
  const [anchor, setAnchor] = useState(null)
  const button = (
    <Button
      className="fd-notice-action fd-text-button"
      size="small"
      variant={action.variant || "outlined"}
      startIcon={action.icon ? <Icon name={action.icon}/> : undefined}
      endIcon={action.menu ? <Icon name="arrow_drop_down"/> : undefined}
      onClick={(event) => (action.menu ? setAnchor(event.currentTarget) : onClick(null))}
    >
      {action.label}
    </Button>
  )
  if (!action.menu) {
    return button
  }
  return (
    <>
      {button}
      <Menu anchorEl={anchor} open={Boolean(anchor)} onClose={() => setAnchor(null)}>
        {action.menu.map((item, index) => (
          <MenuItem key={index} onClick={() => { setAnchor(null); onClick(index) }}>{item}</MenuItem>
        ))}
      </Menu>
    </>
  )
}

function Notice({notice, onAction}) {
  const [details, setDetails] = useState(false)
  return (
    <div className={`fd-chat-notice ${notice.severity}`} role="status">
      <Icon name={NOTICE_ICONS[notice.severity] || "info"} className="fd-notice-icon"/>
      <div className="fd-notice-body">
        <div className="fd-notice-title">{notice.title}</div>
        {notice.text ? <div className="fd-notice-text">{notice.text}</div> : null}
        {notice.actions?.length ? (
          <div className="fd-notice-actions">
            {notice.actions.map((action, index) => (
              <NoticeAction
                key={index}
                action={action}
                onClick={(item) => (action.details ? setDetails(!details) : onAction(index, item))}
              />
            ))}
          </div>
        ) : null}
        {details ? (
          <div className="fd-notice-details">
            <pre className="fd-notice-details-text">{notice.details}</pre>
            <CopyButton text={notice.details || ""} label="Copy the details"/>
          </div>
        ) : null}
      </div>
    </div>
  )
}

function Placeholder() {
  return (
    <div className="fd-answer-placeholder" role="status">
      <div className="fd-placeholder-note">
        <Icon name="bar_chart"/>
        The answer will appear here when it's ready
        <span className="fd-dots" aria-hidden="true"><i/><i/><i/></span>
      </div>
      <div className="fd-placeholder-bars" aria-hidden="true">
        {BARS.map((height, index) => <i key={index} style={{height: `${height}%`}}/>)}
      </div>
    </div>
  )
}

export function render({model}) {
  const [summary] = model.useState("summary")
  const [note] = model.useState("note")
  const [status] = model.useState("status")
  const [open] = model.useState("open")
  const [started] = model.useState("started")
  const [seconds] = model.useState("seconds")
  const [clock] = model.useState("clock")
  const [steps] = model.useState("steps")
  const [modelLabel] = model.useState("model_label")
  const [modelCalls] = model.useState("model_calls")
  const [trace] = model.useState("trace")
  const [notices] = model.useState("notices")
  const [placeholder] = model.useState("placeholder")
  const [showSteps] = model.useState("show_steps")

  const [shown, setShown] = useState(open)
  const [showModels, setShowModels] = useState(false)
  useEffect(() => setShown(open), [open])

  const running = status === "running"
  const offset = useOffset(clock)
  const duration = formatDuration(elapsed({seconds, started}, Date.now() / 1000 + offset))
  const label = duration ? `${summary} · ${duration}` : summary
  const toggle = () => {
    setShown(!shown)
    model.send_msg({type: "toggle", open: !shown})
  }
  const sqlSteps = steps.filter((step) => step.sql_link)

  return (
    <>
      <style>{CSS}</style>
      {showSteps ? (
        <div className={`fd-what-i-did${shown ? " open" : ""}`}>
          <div className="fd-what-i-did-head">
            <Box component="span" className={`fd-what-i-did-summary ${status}`} sx={{minWidth: 0}}>
              <Button
                variant="text"
                size="small"
                aria-expanded={shown}
                aria-label={`${label}${note ? `, ${note}` : ""}, ${shown ? "collapse" : "expand"}`}
                startIcon={<Icon name={ICONS[status] || ICONS.success}/>}
                endIcon={<Icon name={shown ? "expand_less" : "expand_more"}/>}
                onClick={toggle}
              >
                <span>{summary}<Elapsed item={{seconds, started}} offset={offset} active={running} className="fd-time" prefix=" · "/></span>
              </Button>
            </Box>
            {note ? <span className="fd-what-i-did-failed">· {note}</span> : null}
          </div>
          {shown ? (
            <div className="fd-what-i-did-body">
              <div role="list" aria-label="What I did">
                {steps.map((step, index) => <Step key={`${index}-${step.id}`} step={step} offset={offset} active={running}/>)}
              </div>
              {sqlSteps.length ? (
                <div className="fd-step-sql-links">
                  {sqlSteps.map((step, index) => (
                    <span key={`${index}-${step.id}`} className="fd-sql-on-card">
                      <Button
                        className="fd-text-button"
                        size="small"
                        variant="text"
                        startIcon={<Icon name="code"/>}
                        onClick={() => model.send_msg({type: "sql", step: step.id})}
                      >
                        SQL on the card
                      </Button>
                    </span>
                  ))}
                </div>
              ) : null}
              <div className="fd-what-i-did-foot">
                <span className="fd-model-label">{modelLabel}</span>
                {modelCalls.length ? (
                  <Button className="fd-show-model-calls fd-text-button" size="small" variant="text" onClick={() => setShowModels(!showModels)}>
                    {showModels ? "Hide model calls" : "Show model calls"}
                  </Button>
                ) : null}
                {trace ? (
                  <Button className="fd-open-trace fd-text-button" size="small" variant="text" onClick={() => model.send_msg({type: "trace"})}>
                    Open the trace
                  </Button>
                ) : null}
              </div>
              {showModels && modelCalls.length ? (
                <div className="fd-model-call-list">
                  {modelCalls.map((line, index) => <div key={index}>{line}</div>)}
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : null}
      {notices.length ? (
        <div className="fd-notices">
          {notices.map((notice, index) => (
            <Notice
              key={`${index}-${notice.title}`}
              notice={notice}
              onAction={(action, item) => model.send_msg({type: "notice", notice: index, ...(notice.key ? {key: notice.key} : {}), action, item})}
            />
          ))}
        </div>
      ) : null}
      {placeholder ? <Placeholder/> : null}
    </>
  )
}
