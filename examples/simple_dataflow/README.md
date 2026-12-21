# Simple Dataflow Example

Three components that can be wired together in the dashboard editor:

- **Category Selector**: outputs a category string
- **Item Counter**: outputs a numeric count
- **Category Display**: receives and displays a category

## Run

```bash
flowdash serve examples/simple_dataflow/
```

Create a dashboard from **New dashboard**, add the selector and display,
then draw an edge from the selector's `category` output to the display's
`category` input.
