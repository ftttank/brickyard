"""R17239: what kind of text a prompt is, so a review (control/memreview.py) knows what it may change in it.

A prompt's front matter (a RULE.md; any text file that holds prompts uses the same line) says it in `class:`:

    class: interface            the whole text is of one class
    class:                      a text that mixes them: one line per class, each naming its part
      - wish: "Never push on your own initiative"
      - interface: the rest

    interface   how the program is used: commands, what it does by itself. Checked against the code
    wish        what the user requires. The words may change, the meaning stays
    habit       a mistake models make, and what to do instead. Whether they still make it shows only in the cards done

No `class:` line: the text counts as still to be reviewed (needs_review), never as `interface`."""
from .prompttext import texts

TEXT = texts(__file__)
CLASSES = ('interface', 'wish', 'habit')


def parse(value):
    """The value of a `class:` line (a string, or the list of its `- ` lines) -> [(class, part)], part '' for the
    whole text; None when there is none. ValueError: a word that is no class, or a mixed text that does not say which
    part is which."""
    lines = [value] if isinstance(value, str) else list(value or ())
    out = []
    for ln in lines:
        cls, _, part = ln.partition(':')
        cls, part = cls.strip().lower(), part.strip()
        if cls not in CLASSES:
            raise ValueError(TEXT('parse.unknown', line=f'{ln!r}', classes=", ".join(CLASSES)))
        if not part and len(lines) > 1:
            raise ValueError(TEXT('parse.no-part', line=f'{ln!r}', cls=cls))
        out.append((cls, part))
    return out or None


def read(value):
    """parse() for a reader that must not stop at a bad line: that counts as none."""
    try:
        return parse(value)
    except ValueError:
        return None


def needs_review(classes):
    """Do these classes (parse's) leave more to judge than how the program is used? All but a pure `interface` one."""
    return not classes or any(c != 'interface' for c, _ in classes)


def words(classes):
    """-> `wish ("Never push ..."), interface (the rest)`."""
    return ', '.join(c + (f' ({p})' if p else '') for c, p in classes or ())
