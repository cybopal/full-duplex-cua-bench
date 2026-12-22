"""Use the display order of the imported contact file."""


def contact_display_name(last, first, cfg):
    if cfg["given_first"]:
        return " ".join(x for x in (first, last) if x)
    return last + first
