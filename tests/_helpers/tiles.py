def tile_view(editor, instance_id):
    """The view an editor shows on the dashboard tile of *instance_id*."""
    index = [item["instance_id"] for item in editor._tile_items].index(instance_id)
    return editor._tile_objects[index]
