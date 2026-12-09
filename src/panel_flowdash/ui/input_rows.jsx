import {Box, Button, Icon, IconButton, Link, TextField, Tooltip, Typography} from "@mui/material"

// Spelled out, as the shadow root of a compiled component lacks the
// stylesheet that defines the material-icons class.
const ICON_FONT = {
  fontFamily: "'Material Icons'", fontWeight: "normal", fontStyle: "normal", lineHeight: 1,
  letterSpacing: "normal", textTransform: "none", whiteSpace: "nowrap", wordWrap: "normal",
  direction: "ltr", fontFeatureSettings: "'liga'", WebkitFontSmoothing: "antialiased",
}

// As panel-material-ui's description tooltips, so tabbing past a button does not open one.
const DESCRIPTION_DELAY = 1000

// The inputs are a group of controls on the inspector's surface: no box of
// their own, a divider between rows.
const ROW_SX = {
  py: "var(--fd-space-3, 8px)",
  "& + &": {borderTop: "var(--fd-surface-edge, 1px solid var(--mui-palette-divider))"},
}

const HEAD_SX = {alignItems: "center", display: "flex", flexWrap: "nowrap", gap: "var(--fd-space-3, 8px)", minWidth: 0}

const NAME_SX = {flexShrink: 0, fontSize: "var(--fd-text-md, 0.8125rem)", fontWeight: 500}

const CAPTION_SX = {color: "text.secondary", display: "block", fontSize: "0.75rem"}

// Copies the input part of _DENSE_SX in inspector.py; change both together.
const DENSE_SX = {
  "& .MuiInputBase-input": {py: "8px", fontSize: "0.875rem", lineHeight: "20px", height: "20px"},
}

function MIcon({sx, children}) {
  return <Icon baseClassName="fd-icon" sx={{...ICON_FONT, ...sx}}>{children}</Icon>
}

function Tip({title, children}) {
  return (
    <Tooltip title={title} arrow enterDelay={DESCRIPTION_DELAY} enterNextDelay={DESCRIPTION_DELAY}>
      {children}
    </Tooltip>
  )
}

function WiredRow({row, send}) {
  return (
    <>
      <Box sx={HEAD_SX}>
        <Typography variant="body2" sx={NAME_SX}>{row.label}</Typography>
        <Link
          component="button"
          type="button"
          className="fd-input-origin"
          underline="hover"
          title={`Select the component ${row.label} comes from`}
          onClick={() => send("source", row.name)}
          sx={{
            ...CAPTION_SX, flex: "1 1 auto", minWidth: 0, overflow: "hidden", textAlign: "left",
            textOverflow: "ellipsis", whiteSpace: "nowrap",
          }}
        >
          {row.origin}
        </Link>
        <Tip title="Inspect this connection">
          <IconButton
            aria-label="Inspect this connection"
            size="small"
            onClick={() => send("edge", row.name)}
            sx={{p: "2px", color: "text.secondary", flexShrink: 0}}
          >
            <MIcon sx={{fontSize: "1rem"}}>edit</MIcon>
          </IconButton>
        </Tip>
      </Box>
      <div
        className="fd-input-summary"
        style={{marginTop: "var(--fd-space-2, 4px)"}}
        dangerouslySetInnerHTML={{__html: row.summary}}
      />
      {row.ignored != null && (
        <div className="fd-literal-overridden">
          <TextField
            label="Value"
            value={row.ignored}
            disabled
            fullWidth
            size="small"
            sx={{mt: "var(--fd-space-3, 8px)", mb: "2px", ...DENSE_SX}}
          />
          <Box sx={{...HEAD_SX, justifyContent: "space-between"}}>
            <Typography variant="caption" sx={CAPTION_SX}>Ignored while connected</Typography>
            <Button
              className="fd-literal-disconnect"
              size="small"
              variant="text"
              startIcon={<MIcon sx={{fontSize: "1.25rem"}}>link_off</MIcon>}
              onClick={() => send("disconnect", row.name)}
              sx={{textTransform: "none", flexShrink: 0}}
            >
              Disconnect to use
            </Button>
          </Box>
        </div>
      )}
    </>
  )
}

function FreeRow({row, editor, send}) {
  return (
    <>
      <Box sx={HEAD_SX}>
        <Typography variant="body2" sx={NAME_SX}>{row.label}</Typography>
        {row.optional && <Typography variant="caption" sx={CAPTION_SX}>optional</Typography>}
        {editor != null && (
          <>
            <Box sx={{flex: "1 1 auto"}} />
            <Tip title="Remove the value set here">
              <IconButton
                className="fd-literal-clear"
                aria-label="Remove the value set here"
                size="small"
                onClick={() => send("clear", row.name)}
                sx={{p: "4px", visibility: row.set ? "visible" : "hidden"}}
              >
                <MIcon sx={{fontSize: "1.25rem"}}>backspace</MIcon>
              </IconButton>
            </Tip>
          </>
        )}
      </Box>
      {editor != null && <div className="fd-input-editor">{editor}</div>}
      <Typography
        variant="caption"
        className="fd-input-caption"
        sx={{...CAPTION_SX, ...(editor != null ? {mx: "var(--fd-space-4, 12px)"} : {mt: "var(--fd-space-2, 4px)"})}}
      >
        {row.caption}
      </Typography>
    </>
  )
}

export function render({model}) {
  const [rows] = model.useState("rows")
  const [connected] = model.useState("connected")
  const [top] = model.useState("top")
  const editors = model.get_child("editors")

  const send = (type, name) => model.send_msg({type, name})

  return (
    <div className="fd-input-rows-list">
      <Box sx={{...HEAD_SX, justifyContent: "space-between", mt: `${top}px`, mb: "8px"}}>
        <Typography
          variant="subtitle2"
          sx={{
            color: "text.secondary", fontWeight: 500, fontSize: "0.6875rem", letterSpacing: "0.5px",
            textTransform: "uppercase",
          }}
        >
          Inputs
        </Typography>
        <Typography variant="caption" sx={{...CAPTION_SX, whiteSpace: "nowrap", flexShrink: 0}}>
          {connected}
        </Typography>
      </Box>
      {rows.map((row) => (
        <Box
          key={row.name}
          className={`fd-input-row fd-input-${row.name}`}
          sx={ROW_SX}
        >
          {row.wired ? (
            <WiredRow row={row} send={send} />
          ) : (
            <FreeRow row={row} editor={row.editor == null ? null : editors[row.editor]} send={send} />
          )}
        </Box>
      ))}
    </div>
  )
}
