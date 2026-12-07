"""Create a new research artifact without replacing its inputs or an existing result."""


def write_new(path, payload):
    with path.open("xb") as stream:
        stream.write(payload)
