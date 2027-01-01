import {useRef} from "react"
import {IconButton} from "@mui/material"
import {
  Box, Divider, ELLIPSIS, IconActionsView, MetaLineView, MIcon, MONO, StatusDot, Tip, Typography, useWidth,
} from "./material_parts"

const SIZE = {
  sm: {
    icon: 20, avatar: 28,
    title: {fontSize: "var(--fd-text-md, 0.8125rem)", fontWeight: 500, lineHeight: "18px"},
  },
  md: {icon: 20, avatar: 36, title: {typography: "subtitle1", fontWeight: 500, lineHeight: 1.3}},
  lg: {icon: 24, avatar: 40, title: {typography: "h6", lineHeight: 1.3}},
}

const MESSAGE_COLOR = {
  secondary: "text.secondary", info: "info.dark", warning: "warning.dark", error: "error.main",
}

// A bar's inset; the message lines up with the title, past the icon and the gap after it.
const BAR_INSET = 2

function Lead({icon, avatar, size}) {
  const s = SIZE[size] ?? SIZE.sm
  if (avatar) {
    return (
      <Box
        className="fd-panel-header-avatar"
        aria-hidden="true"
        sx={{
          display: "flex", alignItems: "center", justifyContent: "center", flex: "none",
          width: s.avatar, height: s.avatar, borderRadius: "8px", mr: 0.5,
          bgcolor: "primary.main", color: "primary.contrastText",
        }}
      >
        <MIcon sx={{fontSize: s.icon}}>{icon}</MIcon>
      </Box>
    )
  }
  return (
    <Box
      className="fd-panel-header-icon"
      aria-hidden="true"
      sx={{
        display: "flex", alignItems: "center", justifyContent: "center", flex: "none",
        width: s.icon + 4, height: s.icon + 4,
        // pmui's tint of the primary colour for text, which keeps its contrast on a dark page.
        color: "var(--mui-palette-primary-text, var(--mui-palette-primary-main))",
      }}
    >
      <MIcon sx={{fontSize: s.icon}}>{icon}</MIcon>
    </Box>
  )
}

function Info({description}) {
  return (
    <Box component="span" className="fd-panel-header-info" sx={{display: "inline-flex", flex: "none"}}>
      <Tip title={description}>
        {/* A button, so keyboard focus opens its tooltip as hover does. */}
        <IconButton
          aria-label={description}
          size="small"
          sx={{width: 16, height: 16, p: 0, color: "text.disabled", cursor: "default"}}
        >
          <MIcon sx={{fontSize: "1rem"}}>info_outline</MIcon>
        </IconButton>
      </Tip>
    </Box>
  )
}

// A Panel child placed in the header's line: one that stretches shares the room left, others take what they need.
function Slot({child, inline}) {
  const model = child.props.model
  const stretch = /^(stretch|scale)_(width|both)$/.test(model?.sizing_mode ?? "")
  const sx = inline
    ? stretch
      ? {flex: "1 1 0", minWidth: model?.min_width ?? 0}
      : {flex: "0 1 auto", minWidth: 0, maxWidth: "25%"}
    : {width: "100%", minWidth: 0}
  return <Box className="fd-panel-header-slot" sx={{display: "flex", alignItems: "center", ...sx}}>{child}</Box>
}

export function render({model}) {
  const [title] = model.useState("title")
  const [subtitle] = model.useState("subtitle")
  const [description] = model.useState("description")
  const [icon] = model.useState("icon")
  const [avatar] = model.useState("avatar")
  const [titleMono] = model.useState("title_mono")
  const [status] = model.useState("status")
  const [statusLabel] = model.useState("status_label")
  const [message] = model.useState("message")
  const [messageTone] = model.useState("message_tone")
  const [meta] = model.useState("meta")
  const [actions] = model.useState("actions")
  const [menuLabel] = model.useState("menu_label")
  const [menuClasses] = model.useState("menu_classes")
  const [size] = model.useState("size")
  const [variant] = model.useState("variant")
  const [layout] = model.useState("layout")
  const [stackBelow] = model.useState("stack_below")
  const [overflowBelow] = model.useState("overflow_below")
  const [touch] = model.useState("touch")
  const [divider] = model.useState("divider")
  const [visibleExtras] = model.useState("visible_extras")
  const extras = model.get_child("extras")
  const trailing = model.get_child("trailing")

  const ref = useRef(null)
  const width = useWidth(ref)
  const measured = width != null && width > 0
  const inline = stackBelow ? measured && width >= stackBelow : layout === "inline"
  const folded = Boolean(overflowBelow) && measured && width < overflowBelow
  const bar = variant === "bar"
  const s = SIZE[size] ?? SIZE.sm
  const shown = extras.filter((_, index) => visibleExtras[index] !== false)
  const onAction = (name) => model.send_msg({type: "action", name})

  const titleText = (
    <Typography
      component="div"
      className="fd-panel-header-title"
      sx={{...s.title, ...ELLIPSIS, minWidth: 0, flex: "0 1 auto", fontFamily: titleMono ? MONO : undefined}}
    >
      {title}
    </Typography>
  )
  const sub = (subtitle || description) && (
    <Box sx={{display: "flex", alignItems: "center", gap: "4px", minWidth: 0, flex: "0 1 auto"}}>
      {subtitle && (
        <Typography
          component="div"
          variant="caption"
          className="fd-panel-header-subtitle"
          sx={{color: "text.secondary", lineHeight: "16px", ...ELLIPSIS, minWidth: 0}}
        >
          {subtitle}
        </Typography>
      )}
      {description && <Info description={description} />}
    </Box>
  )
  const heading = (
    <Box
      className="fd-panel-header-heading"
      sx={{
        display: "flex", minWidth: 0,
        ...(inline
          ? {flexDirection: "row", alignItems: "center", gap: 1, flex: "0 1 auto", maxWidth: shown.length ? "30%" : "none"}
          : {flexDirection: "column", alignItems: "stretch", flex: "1 1 0", my: bar ? 1 : 0}),
      }}
    >
      {titleText}
      {sub}
      {meta.length > 0 && <MetaLineView items={meta} sx={inline ? {flex: "0 1 auto"} : undefined} />}
    </Box>
  )
  const messageLine = message && (
    <Box
      className="fd-panel-header-message"
      role="status"
      sx={{
        color: MESSAGE_COLOR[messageTone] ?? MESSAGE_COLOR.secondary,
        fontSize: "var(--fd-text-sm, 0.75rem)", lineHeight: "var(--fd-text-sm-line, 16px)", minWidth: 0,
        ...(inline
          ? {...ELLIPSIS, flex: "0 1 auto", maxWidth: "15%"}
          : {whiteSpace: "pre-wrap", overflowWrap: "anywhere", maxHeight: 96, overflowY: "auto"}),
      }}
    >
      {message}
    </Box>
  )
  const lead = icon ? <Lead icon={icon} avatar={avatar} size={size} /> : null
  // Below the title: past the bar's inset, the icon and the gap after it.
  const indent = lead ? `calc(${bar ? `${BAR_INSET * 8}px + ` : ""}${(avatar ? s.avatar : s.icon + 4) + 4}px)` : bar ? `${BAR_INSET * 8}px` : 0

  return (
    <Box
      ref={ref}
      className={`fd-panel-header ${inline ? "fd-inline" : "fd-stacked"}`}
      sx={{
        width: "100%", minWidth: 0, boxSizing: "border-box",
        borderBottom: divider ? 1 : 0, borderColor: "divider",
      }}
    >
      <Box
        className="fd-panel-header-row"
        sx={{
          display: "flex", alignItems: "center", flexWrap: "nowrap", columnGap: "4px", minWidth: 0,
          ...(bar ? {pl: inline ? 1 : BAR_INSET, pr: 1, minHeight: inline ? 40 : 54} : {}),
        }}
      >
        {lead}
        {heading}
        {inline && shown.length > 0 && <Divider orientation="vertical" flexItem sx={{mx: 0.5, my: 1}} />}
        {inline && extras.map((child, index) => (
          <Box key={child.key} sx={{display: visibleExtras[index] === false ? "none" : "contents"}}>
            <Slot child={child} inline />
          </Box>
        ))}
        {inline && messageLine}
        <Box sx={{display: "flex", alignItems: "center", flex: "none", gap: "4px", ml: "auto"}}>
          {status && <StatusDot status={status} label={statusLabel || status} />}
          {trailing.length > 0 && (
            <Box className="fd-panel-header-trailing" sx={{display: "flex", alignItems: "center", gap: "4px"}}>
              {trailing}
            </Box>
          )}
          <IconActionsView
            actions={actions}
            size={size === "sm" ? "sm" : "md"}
            touch={touch}
            folded={folded}
            menuLabel={menuLabel}
            menuClass={menuClasses.join(" ")}
            onAction={onAction}
          />
        </Box>
      </Box>
      {!inline && (messageLine || shown.length > 0) && (
        <Box
          className="fd-panel-header-below"
          sx={{
            display: "flex", flexDirection: "column", gap: "4px", minWidth: 0,
            pl: indent, pr: bar ? BAR_INSET : 0, pb: bar ? 1 : 0, mt: bar ? 0 : 0.5,
          }}
        >
          {messageLine}
          {extras.map((child, index) => (
            <Box key={child.key} sx={{display: visibleExtras[index] === false ? "none" : "contents"}}>
              <Slot child={child} inline={false} />
            </Box>
          ))}
        </Box>
      )}
    </Box>
  )
}
