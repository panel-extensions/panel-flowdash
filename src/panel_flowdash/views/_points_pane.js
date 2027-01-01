// FlowDash preloads Panel's deck.gl for ordinary maps. Loading panel-deckgl's
// own copy in the same document fails deck.gl's version check. Use the existing
// runtime for both views and keep panel-deckgl's binary channel. A geographic
// map draws its basemap as Panel's DeckGL pane does: a MapLibre map that follows
// deck.gl's camera.
function webglAvailable(kind) {
  try {
    const gl = document.createElement('canvas').getContext(kind)
    gl?.getExtension('WEBGL_lose_context')?.loseContext()
    return gl != null
  } catch {
    return false
  }
}

function camera({longitude, latitude, zoom = 0, bearing = 0, pitch = 0} = {}) {
  if (!Number.isFinite(longitude) || !Number.isFinite(latitude)) return {}
  return {center: [longitude, latitude], zoom, bearing, pitch}
}

export async function render({model, el}) {
  const cartesian = model._spec.views?.[0]?.['@@type'] === 'OrthographicView'
  if (!webglAvailable('webgl2')) {
    // A geographic map's WebGL guard already reports a browser without any WebGL.
    if (cartesian || webglAvailable('webgl')) {
      el.textContent = 'Point maps require WebGL 2.'
    }
    return
  }
  const deck = window.deck
  let removed = false
  let plot, basemap, zoomTimer
  // MapLibre only follows window resizes, not the tile's: a sidebar or drawer moves it.
  const resizer = new ResizeObserver(() => basemap?.resize())
  model.on('remove', () => {
    removed = true
    clearTimeout(zoomTimer)
    resizer.disconnect()
    plot?.finalize()
    basemap?.remove()
  })
  const modules = Object.fromEntries(model._layer_modules.map(({name, url}) => [name, url]))
  const [{default: makeLayer}, points] = await Promise.all([import(modules.adapter), import(modules.points)])
  if (removed) return
  const {classes: {DatashaderLayer}} = makeLayer({'@deck.gl/core': deck, '@deck.gl/layers': deck}, points)
  const {data, ...props} = model._layers[0]
  if (data) {
    const source = model._data_sources[data.source]
    const attributes = {}
    for (const name of Object.keys(data.attributes)) {
      const raw = source.get_array(name)
      const Typed = name === 'cat' ? Int32Array : Float64Array
      attributes[name] = {value: raw instanceof Typed ? raw : new Typed(raw)}
    }
    props.data = {length: attributes.x.value.length, attributes}
  }
  const listeners = new Set()
  const channel = {
    send: msg => model.send_msg({type: 'layer_msg', layer: props.id, msg}),
    onMessage(callback) {
      listeners.add(callback)
      return () => listeners.delete(callback)
    },
  }
  model.on('msg:custom', event => {
    if (event?.type !== 'layer_msg' || !event.msg) return
    const buffers = event.buffers ?? []
    if (!Array.isArray(buffers)) return
    const arrays = buffers.map(b => ArrayBuffer.isView(b) ? b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) : b)
    for (const callback of listeners) callback(event.msg, arrays)
  })
  let zoom = model._initial_view_state.zoom
  function syncZoom() {
    clearTimeout(zoomTimer)
    if (model.view_state.zoom !== zoom) model.view_state = {zoom}
  }
  const options = {
    width: '100%', height: '100%',
    initialViewState: model._initial_view_state,
    layers: [new DatashaderLayer(props)],
    userData: {panelChannel: () => channel},
    onClick: ({coordinate}) => {
      syncZoom()
      model.send_msg({type: 'click', coordinate})
    },
    onViewStateChange: ({viewState}) => {
      const view = camera(viewState)
      if (view.center) basemap?.jumpTo(view)
      if (zoom === viewState.zoom) return
      zoom = viewState.zoom
      clearTimeout(zoomTimer)
      zoomTimer = setTimeout(syncZoom, model.throttle?.view ?? 200)
    },
  }
  if (cartesian) {
    plot = new deck.Deck({...options, parent: el, views: new deck.OrthographicView(model._spec.views[0])})
    return
  }
  const style = model._spec.mapStyle
  if (style && window.maplibregl) {
    basemap = new window.maplibregl.Map({
      container: el, style, interactive: false, attributionControl: {compact: true},
      ...camera(model._initial_view_state),
    })
    resizer.observe(el)
  }
  // The scripting DeckGL class fails on the layer's function props, so draw with
  // a plain Deck on a canvas laid over the basemap.
  el.style.position = 'relative'
  const canvas = document.createElement('canvas')
  canvas.style.cssText = 'position: absolute; inset: 0; width: 100%; height: 100%;'
  el.appendChild(canvas)
  plot = new deck.Deck({
    ...options, canvas, controller: model._spec.controller ?? true,
    views: new deck.MapView({repeat: true}),
  })
}
