
def get_added_lines(patch: str | None) -> set[int]:

    added_lines = set()

    if not patch:
        return added_lines

    current_line = None

    for line in patch.splitlines():

        # A new hunk starts.
        if line.startswith("@@"):

            # Example: @@ -10,2 +10,4 @@
            try:
                new_range = line.split("+")[1].split(" ")[0]
                current_line = int(new_range.split(",")[0])
            except (IndexError, ValueError):
                current_line = None

            continue

        if current_line is None:
            continue

        if line.startswith("+++"):
            continue

        if line.startswith("+"):
            added_lines.add(current_line)
            current_line += 1

        elif line.startswith("-"):
            # Deleted lines do not increment the new-file line.
            continue

        else:
            # Context lines exist in both versions.
            current_line += 1

    return added_lines
