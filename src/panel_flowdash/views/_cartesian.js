// FlowDash preloads Panel's deck.gl for ordinary maps. Loading panel-deckgl's
// own copy in the same document fails deck.gl's version check. Use the existing
// runtime for the orthographic view and keep panel-deckgl's binary channel.
export async function render({model, el}) {
  const deck = window.deck
  let removed = false
  let plot
  model.on('remove', () => {
    removed = true
    plot?.finalize()
  })
  const {default: makeLayer} = await import(model._layer_modules[0].url)
  if (removed) return
  const {classes: {DatashaderLayer}} = makeLayer({'@deck.gl/core': deck, '@deck.gl/layers': deck})
  const {data, ...props} = model._layers[0]
  if (data) {
    const source = model._data_sources[data.source]
    const attributes = {}
    for (const name of Object.keys(data.attributes)) {
      const raw = source.get_array(name)
      const Typed = name === 'cat' ? Int32Array : Float64Array
      attributes[name] = {value: new Typed(raw)}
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
  model.on('msg:custom', ({type, msg, buffers}) => {
    if (type !== 'layer_msg') return
    const arrays = buffers.map(b => ArrayBuffer.isView(b) ? b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) : b)
    for (const callback of listeners) callback(msg, arrays)
  })
  plot = new deck.Deck({
    parent: el, width: '100%', height: '100%',
    views: new deck.OrthographicView(model._spec.views[0]),
    initialViewState: model._initial_view_state,
    layers: [new DatashaderLayer(props)],
    userData: {panelChannel: () => channel},
    onClick: ({coordinate}) => model.send_msg({type: 'click', coordinate}),
    onViewStateChange: ({viewState: {zoom}}) => {
      if (model.view_state.zoom !== zoom) model.view_state = {zoom}
    },
  })
}
