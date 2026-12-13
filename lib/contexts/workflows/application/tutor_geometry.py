"""Continue a single approved solution once. Rendering is only needed on the way to a figure."""


def generate_companion(*, run, output, selected, prepare, render, teach):
    model, stage, statuses = prepare(run, output, selected)
    if not stage:
        return statuses
    source = output / "input.jsonl"
    if stage == "draw":
        draw = output / "draw"
        sketches = teach("draw", model, source, draw, run)
        statuses.update({key: "render_failed" if value == "review_passed" else value
                         for key, value in sketches.items()})
        if "review_passed" not in sketches.values():
            return statuses
        source = render(draw, output / "figures")
        run = draw
    target = "chat" if stage == "text" else "illustrated"
    statuses.update(teach(target, model, source, output / "solution", run))
    return statuses
