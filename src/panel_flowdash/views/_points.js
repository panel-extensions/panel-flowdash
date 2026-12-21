import {createDatashaderLayer, Selection} from 'datashader-js/deckgl'

export default (imports) => {
  const {CompositeLayer} = imports['@deck.gl/core']
  const DatashaderLayer = createDatashaderLayer({...imports['@deck.gl/core'], ...imports['@deck.gl/layers']})

  // The host intersects the geometry with peer brushes. Do not select twice,
  // or draw the local brush before the combined selection arrives.
  class BrushLayer extends DatashaderLayer {
    static layerName = 'BrushLayer'

    // datashader-js #108 checks event.target on window. Across Panel's
    // shadow roots that is the host, not the canvas that received the drag.
    _updateGestures() {
      super._updateGestures()
      const canvas = this._canvas()
      if (!canvas) return
      const tool = this.props.selectionTool
      canvas.dataset.selectionTool = tool ?? 'pan'
      if (tool) canvas.style.setProperty('cursor', 'crosshair', 'important')
      else canvas.style.removeProperty('cursor')
      const gestures = this.state.gestures
      if (!gestures || Object.hasOwn(gestures, 'target')) return
      const target = gestures.target.bind(gestures)
      gestures.target = event => target({target: event.composedPath()[0]})
    }

    select(geometry) {
      const {viewport} = this.context
      this.props.channel.send({kind: 'geometry', geometry, bounds: viewport.getBounds(),
        size: [viewport.width, viewport.height]})
    }

    clearSelection() {
      this.select(null)
    }
  }

  class Points extends CompositeLayer {
    static layerName = 'DatashaderLayer'

    initializeState() {
      const channel = this.context.userData.panelChannel(this.id)
      const pending = new Map()
      let seq = 0
      const source = (overlay) => ({
        request: (request) => new Promise((resolve, reject) => {
          const token = ++seq
          pending.set(token, {resolve, reject})
          channel.send({kind: 'aggregate', overlay, token, request})
        }),
      })
      const off = channel.onMessage((msg, buffers) => {
        if (msg.kind === 'aggregate') {
          const job = pending.get(msg.token)
          if (!job) return
          pending.delete(msg.token)
          if (msg.error) job.reject(new Error(msg.error))
          else job.resolve(buffers[0])
          return
        }
        const layer = this.getCurrentLayer()
        if (!layer) return
        if (msg.kind === 'tool') {
          layer.setState({tool: msg.tool})
          return
        }
        // Changing only the overlay source invalidates its outstanding requests
        // without dropping the cached all-points texture or resetting the camera.
        let overlay = null
        if (msg.active && layer.props.server) {
          overlay = {aggregateSource: source(true)}
        } else if (msg.active) {
          const {length, attributes} = layer.props.data
          const rows = Selection.decode(new Uint8Array(buffers[0]), length).toIndices()
          const data = {}
          for (const [name, {value}] of Object.entries(attributes)) {
            const selected = new value.constructor(rows.length)
            for (let i = 0; i < rows.length; i++) selected[i] = value[rows[i]]
            data[name] = selected
          }
          overlay = {data}
        }
        layer.setState({overlay})
      })
      this.setState({channel, off, pending, base: this.props.server ? source(false) : null})
      channel.send({kind: 'ready'})
    }

    finalizeState(context) {
      this.state.off()
      for (const job of this.state.pending.values()) job.reject(new Error('Map closed'))
      super.finalizeState(context)
    }

    renderLayers() {
      const {channel, base, overlay, tool} = this.state
      const {data, labels, colors} = this.props
      const options = {
        x: 'x', y: 'y', coordinates: this.props.coordinates, dynspread: true,
        agg: labels.length ? 'count_cat' : 'count', shading: labels.length ? 'predominance' : 'mix',
        category: labels.length ? 'cat' : null, categories: labels, color_key: colors,
        server_color_sum_categories: null, max_server_pixels: this.props.maxPixels,
      }
      return [
        new BrushLayer({...options, id: `${this.id}-base`, data, channel,
          selectionTool: tool, aggregateSource: base, opacity: overlay ? 0.2 : 1}),
        overlay && new DatashaderLayer({...options, id: `${this.id}-overlay`, ...overlay}),
      ]
    }
  }
  return {classes: {DatashaderLayer: Points}}
}
