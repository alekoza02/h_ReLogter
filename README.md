# Some info

This project aims to help decorate Logs by merging them into a customazibale report in LaTeX. Add inside your code the desired `ReLogter` function and obtain at then end a report ready to be sent to your manager :D

The finished PDF can be e-mailed or sent on Telegram automatically, and plots can be shown live while the program runs.

### Requirements
- Python >= 3.12 and `matplotlib`
- A LaTeX installation with `latexmk` on the `PATH` (only needed to compile the PDF)

# Usage

### Initialization
Initialize the ReLogter with this snippet:

```python
logger = ReLogter("output_file_name")
logger.initialize_document(use_default_packages=True)
```

Options of `ReLogter(...)`:

| Option | Default | Meaning |
|---|---|---|
| `show_errors` | `False` | Print LaTeX's output while compiling |
| `live_update` | `False` | Write the `.tex` after every call instead of at the end (see below) |
| `latex_style` | `True` | Make matplotlib use LaTeX text and a serif font (`LATEX_STYLE_RCPARAMS`). Importing the module never changes matplotlib; pass `False` to keep your own settings |
| `enabled` | `True` | With `False` every call is a no-op (see below) |
| `metadata` | `False` | With `True`, a final page with run information is added (see below) |

### Available functions
Use the following functions to create your report in LaTeX:

```python
logger.write_title("Title", "Author")
logger.write_section("Section")
logger.write_message("Message")
logger.write_matrix(np.array([[0, 1], [1, 0]]))
logger.write_itemize("a", 3.5, ["nested", "list"])  # lists/tuples become nested itemizes
logger.write_table(results, "Caption")  # results is a Dictionary
logger.write_plot(figure)  # figure is a matplotlib.Figure
```

Tables: each dictionary key is a column (or a row with `orientation_horizontal=True`). Values can be lists, arrays or single values (a single value is a one-element column); shorter columns are padded with empty cells.

### Plots
`write_plot(fig, caption="", label="", size=None, output_name="plot", output_extension="jpg", dpi=300, use_cached=False, tight_layout=True)`

- Images are saved in `output_plots/` next to the report, named `<output_name>_<n>`, where `n` counts the `write_plot` calls with that name in the current run.
- With `use_cached=True`, an image that already exists with the same name is reused instead of being rendered again (so plot #2 is always matched with the file of plot #2 from the previous run).
- When the PDF is compiled, images in `output_plots/` that the report doesn't use are deleted.
- A `\label{fig:<label>}` is only written if you pass a `label`.

### Live plots
`write_interactive_plot(fig, **same_arguments_as_write_plot)` shows the figure in a window that keeps refreshing. The image saved in the report is updated again when you close the window. It needs the Tk backend (`ReLogter(..., live_update=True)` selects it).

### Live update
With `live_update=True` the `.tex` file is rewritten after every call and always ends with `\end{document}`, so you can open it (or compile it) while your program is still running, even if the program crashes.

### Run information page
`ReLogter(..., metadata=True)` adds a last page, "Run information", when you call `close_document()`: date, duration (since the logger was created), host, user, Python version and the git commit of the script's repository (with a note if there are uncommitted changes, or `n/a` outside a repository).

### Switching reporting off
`ReLogter(..., enabled=False)` turns every call into a no-op: no `.tex`, no images, no compilation, no e-mail or Telegram message, and no changes to matplotlib. Figures passed to `write_plot` are still closed, like the real thing does, so long runs don't pile up open figures. The rest of your script stays untouched:

```python
logger = ReLogter("report", enabled=not args.no_report)
```

### Special characters
Messages, captions and titles are raw LaTeX, so `$\mu$` works but a bare `_` or `%` would break the compilation. For plain text use the helper:

```python
from relogter import escape_latex

logger.write_message(escape_latex("file_name.py: 100% done"))  # also available as ReLogter.escape
```

`$...$` math is left untouched (`keep_math=False` escapes it too).

### Contexts
Use the contexts to create more complex impaginations:

- Minipages: 
    ```python
    ReLogter.minipage_context
    ```

### Contexts usage examples

```python
logger.minipage_context.set_width(0.45)
with logger.minipage_context:
    logger.write_message("Message in minipage 1")

logger.minipage_context.set_hfill()

logger.minipage_context.set_width(0.45)
with logger.minipage_context:
    logger.write_message("Message in minipage 2")
```

### Saving and compiling
When you are finished, save everything and if you have LaTeX installed, compile it!

```python
logger.close_document()
logger.compile_into_pdf()
```

If LaTeX fails, `compile_into_pdf` raises a `RuntimeError` that includes the first LaTeX error from the log.

### Sending the report by e-mail
Copy `credentials_template.ini` to `credentials.ini` (it is git-ignored) and fill it in:

```ini
[smtp]
server = smtp.gmail.com
port = 587

[auth]
sender_email = your_email@gmail.com
password = your_app_password

[recipient]
emails = receiver_email1@gmail.com, receiver_email2@gmail.com
```

Then:

```python
try:
    logger.compile_into_pdf()
finally:
    logger.send_report_by_email(config_path="credentials.ini")
```

Each recipient gets their own e-mail with the PDF attached, over a single SMTP login. If the PDF wasn't produced (the compile failed or never ran), the e-mail says that no report was produced and includes the LaTeX error instead. Problems with the e-mail itself (login, connection) raise a `RuntimeError`.

### Sending the report on Telegram
Create a bot with [@BotFather](https://t.me/BotFather) to get its token, then write to the bot once from each account that should receive reports (a bot can't message someone who never started it). Your numeric chat id can be found e.g. with [@userinfobot](https://t.me/userinfobot). Add them to `credentials.ini`:

```ini
[telegram]
token = your_bot_token_from_BotFather
chat_ids = 123456789, 987654321
```

Then:

```python
try:
    logger.compile_into_pdf()
finally:
    logger.send_report_by_telegram(config_path="credentials.ini")
```

Each chat receives the PDF with a short caption. As with e-mail, if the PDF wasn't produced they receive a text message with the LaTeX error instead. Every chat is tried even if one fails, and a `RuntimeError` listing the failures is raised at the end (the token never appears in error messages). The e-mail and Telegram sections are independent: configure only the one you use. Telegram's limit for files sent by bots is 50 MB.
