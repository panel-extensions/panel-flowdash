import {Alert, Button, Icon, Typography} from "@mui/material"

// Spelled out, as the shadow root of a compiled component lacks the
// stylesheet that defines the material-icons class.
const ICON_FONT = {
  fontFamily: "'Material Icons'", fontWeight: "normal", fontStyle: "normal", lineHeight: 1,
  letterSpacing: "normal", textTransform: "none", whiteSpace: "nowrap", wordWrap: "normal",
  direction: "ltr", fontFeatureSettings: "'liga'", WebkitFontSmoothing: "antialiased",
}

const ICONS = {error: "error_outline", warning: "hourglass_empty", info: "info"}

const CAPTION_SX = {color: "text.secondary", display: "block"}

function MIcon({children}) {
  return <Icon baseClassName="fd-icon" sx={{...ICON_FONT, fontSize: 18}}>{children}</Icon>
}

export function render({model}) {
  const [issues] = model.useState("issues")
  const [more] = model.useState("more")

  return (
    <div className="fd-issue-list-items">
      <Typography
        variant="subtitle2"
        sx={{color: "text.secondary", fontWeight: 500, mt: "16px", mb: "4px"}}
      >
        {issues.length ? `Issues (${issues.length + more})` : "Issues"}
      </Typography>
      {issues.length === 0 && (
        <Alert severity="success" sx={{py: 0, fontSize: "0.875rem"}}>All outputs up to date.</Alert>
      )}
      {issues.map((issue, index) => issue.target ? (
        <Button
          key={index}
          className="fd-issue"
          color={issue.severity}
          variant="outlined"
          size="small"
          fullWidth
          startIcon={<MIcon>{ICONS[issue.severity] || "info"}</MIcon>}
          onClick={() => model.send_msg({type: "issue", index})}
          sx={{justifyContent: "flex-start", textAlign: "left", textTransform: "none", mb: "6px"}}
        >
          {issue.label}
        </Button>
      ) : (
        <Alert key={index} className="fd-issue" severity={issue.severity} sx={{mb: "6px"}}>
          {issue.label}
        </Alert>
      ))}
      {more > 0 && <Typography variant="caption" sx={CAPTION_SX}>{`and ${more} more`}</Typography>}
    </div>
  )
}
