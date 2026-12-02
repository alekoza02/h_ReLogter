import subprocess
from pathlib import Path

import matplotlib
import matplotlib.pyplot as plt  # the backend is the caller's choice (live_update switches to TkAgg itself)

import smtplib
import os
import re
import json
import uuid
import sys
import socket
import getpass
import platform
import functools
import urllib.parse
import urllib.request
import urllib.error
import configparser
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.base import MIMEBase
from email import encoders

from time import strftime, perf_counter

LATEX_STYLE_RCPARAMS = {
    "text.usetex": True,  # Use LaTeX for all text
    "font.family": "serif",  # Use serif fonts (like in LaTeX)
    "text.latex.preamble": r"\usepackage{amsmath, amssymb}",  # Extra packages
    "path.simplify": True,
    "path.simplify_threshold": 1.0,
}


_LATEX_SPECIAL = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}
_LATEX_SPECIAL_RE = re.compile("[" + re.escape("".join(_LATEX_SPECIAL)) + "]")
_LATEX_MATH_RE = re.compile(r"(\$[^$]+\$)")


def escape_latex(text, keep_math=True):
    """Make plain text safe to put in the report: 'a_b 50%' -> 'a\\_b 50\\%'.

    Nothing in ReLogter calls this for you (messages are raw LaTeX on purpose); use it on plain text, e.g.
    logger.write_message(escape_latex(name)). With keep_math, $...$ segments are left untouched, so
    escape_latex(r"rate_1 is $\\mu_1$") keeps the math; a lone $ is escaped. Note that "costs $5 and $6"
    is indistinguishable from a math segment: pass keep_math=False for text like that."""

    def escape(chunk):
        return _LATEX_SPECIAL_RE.sub(lambda m: _LATEX_SPECIAL[m.group()], chunk)

    text = str(text)
    if not keep_math:
        return escape(text)

    parts = _LATEX_MATH_RE.split(text)  # odd indices are the $...$ segments
    return "".join(part if i % 2 else escape(part) for i, part in enumerate(parts))


def _when_enabled(method):
    """Make a ReLogter method a no-op (returning None) when the logger was created with enabled=False."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        if not self.enabled:
            return None
        return method(self, *args, **kwargs)

    return wrapper


_LIVE_TAIL =b"\n\\end{document}"  # what live_update keeps at the end of the .tex


class ReLogter:
    def __init__(
        self,
        file_name="output",
        compile=True,
        rm_garbage=True,
        live_update=False,
        show_errors=False,
        latex_style=True,
        enabled=True,
        metadata=False,
    ):
        """latex_style: apply LATEX_STYLE_RCPARAMS to matplotlib (global, from now on). Importing this module
        never touches matplotlib; pass False to leave your own matplotlib settings alone.

        enabled: with False every call becomes a no-op (no files, no e-mails, no matplotlib changes; figures given
        to write_plot are just closed), so reporting can be switched off without touching the rest of the script.

        metadata: with True, close_document() adds a last page with date, duration, host, user, Python and git commit."""

        self.file_name = file_name
        self.compile = compile
        self.rm_garbage = rm_garbage
        self.live_update = live_update
        self.show_errors = show_errors
        self.enabled = enabled
        self.metadata = metadata
        self._start_time = perf_counter()

        if latex_style and enabled:
            plt.rcParams.update(LATEX_STYLE_RCPARAMS)

        if live_update and enabled:  # the interactive plots need a Tk window (fig.canvas.manager.window.after)
            matplotlib.use("tkagg")

        self.minipage_context = Minipage(self, 0.45)

        self.__output_string = ""

        self.opened_interactive_plots = []

        self._live_tail_offset = None  # byte offset of _LIVE_TAIL in the .tex (live_update only)

        self.compile_error = None  # LaTeX error of the last failed compile_into_pdf, None if it succeeded

        self._plot_counters = {}  # output_name -> number of write_plot calls so far in this run
        self._used_plot_files = set()  # image file names referenced by this run's report

    escape = staticmethod(escape_latex)  # ReLogter.escape("a_b") == escape_latex("a_b")

    def _start_interactive_refresh(self, fig, plot_path, dpi, tight_layout):
        """Show fig in a window, refresh it ~60 times/s and save it again to plot_path when it is closed."""
        entry = {"fig": fig, "path": plot_path, "dpi": dpi, "tight_layout": tight_layout}
        self.opened_interactive_plots.append(entry)

        window = getattr(fig.canvas.manager, "window", None)
        if window is None or not hasattr(window, "after"):
            return  # non-Tk backend: nothing to refresh, the snapshot saved by write_plot stays

        fig.canvas.mpl_connect("close_event", lambda event: self._on_close_interactive_plot(entry))  # once, not per frame
        plt.show(block=False)
        self._refresh_interactive_plot(entry)

    def _refresh_interactive_plot(self, entry):
        if entry not in self.opened_interactive_plots:  # closed in the meantime: stop the loop
            return

        fig = entry["fig"]
        fig.canvas.draw_idle()
        fig.canvas.flush_events()
        fig.canvas.manager.window.after(16, self._refresh_interactive_plot, entry)

    def _on_close_interactive_plot(self, entry):
        if entry not in self.opened_interactive_plots:
            return
        self.opened_interactive_plots.remove(entry)  # stops the refresh loop
        self._save_figure(entry["fig"], entry["path"], entry["dpi"], entry["tight_layout"])

    @staticmethod
    def _save_figure(fig, plot_path, dpi, tight_layout):
        if tight_layout:
            fig.tight_layout()
        fig.savefig(plot_path, dpi=dpi, transparent=True)

    @_when_enabled
    def initialize_document(
        self, use_default_packages: bool, additional_packages: str = ""
    ):

        packages = self.add_packages(use_default_packages, additional_packages)

        message = (
            r"\documentclass{article}"
            + "\n\n"
            + packages
            + "\n"
            + r"\begin{document}"
            + "\n\n"
        )
        self.__update_buffer(message, file_open_mode="w")

    def add_packages(self, use_default_packages: bool, additional_packages: str = ""):

        packages = ""

        if additional_packages != "":
            packages = packages + additional_packages

        if use_default_packages:
            packages = (
                packages + "\n"
                r"\usepackage[a4paper,margin=2.5cm]{geometry}"
                + "\n"
                + r"\usepackage{caption}"
                + "\n"
                + r"\usepackage{hyperref}"
                + "\n"
                + r"\usepackage{graphicx}"
                + "\n"
                + r"\usepackage{float}"
                + "\n"
                + r"\usepackage{amsmath}"
                + "\n"
                + r"\usepackage{listings}"
                + "\n"
                + r"\usepackage[table]{xcolor}"
            )

        return packages

    def _report_outcome(self):
        """(pdf_path, None) if this run produced a PDF, else (None, human-readable reason)."""
        pdf_path = Path(f"{self.file_name}.pdf")
        if self.compile_error is None and pdf_path.exists():
            return pdf_path, None
        return None, self.compile_error or f"No PDF found at '{pdf_path}' (compile_into_pdf was not run or produced nothing)."

    @_when_enabled
    def send_report_by_email(self, config_path="credentials.ini"):
        """E-mail the PDF to the recipients of config_path.

        If the PDF wasn't produced (compile failed or never ran), a notification with the LaTeX error is sent instead.
        Raises RuntimeError if the e-mail itself can't be sent."""
        m = MailManager()
        m.configure_mail_from_ini(config_path)

        pdf_path, reason = self._report_outcome()
        stamp = strftime("%Y-%m-%d %H:%M:%S")

        if pdf_path is not None:
            m.send_mail(
                recipient_emails=m.recipient_emails,
                subject=f"ReLogter: {self.file_name} @ {stamp}",
                body="Latest report generated by ReLogter.",
                attachment_path=str(pdf_path),
            )
            return

        m.send_mail(
            recipient_emails=m.recipient_emails,
            subject=f"ReLogter: {self.file_name} @ {stamp} - NO REPORT PRODUCED",
            body=f"The program finished, but no LaTeX report was produced.\n\nError:\n{reason}",
        )

    @_when_enabled
    def send_report_by_telegram(self, config_path="credentials.ini"):
        """Send the PDF to the chat ids of the [telegram] section of config_path.

        If the PDF wasn't produced, a text message with the LaTeX error is sent instead.
        Raises RuntimeError if Telegram refuses a message (all chats are tried first)."""
        t = TelegramManager()
        t.configure_from_ini(config_path)

        pdf_path, reason = self._report_outcome()
        stamp = strftime("%Y-%m-%d %H:%M:%S")

        if pdf_path is not None:
            t.send_document(str(pdf_path), caption=f"ReLogter: {self.file_name} @ {stamp}")
            return

        t.send_message(f"ReLogter: {self.file_name} @ {stamp}\nThe program finished, but no LaTeX report was produced.\n\nError:\n{reason}")

    @_when_enabled
    def write_title(self, title: str, author: str, date: str | None = None):
        message = (
            rf"\title{{{title}}}"
            + "\n"
            + rf"\author{{{author}}}"
            + rf"\date{{{r'\today' if date is None else date}}}"
            + "\n\n"
            + r"\maketitle"
            + "\n\n"
            + r"\newpage"
            + "\n\n"
        )
        self.__update_buffer(message)


    @_when_enabled
    def write_newpage(self):
        message = "\n\n" + r"\newpage" + "\n\n"
        self.__update_buffer(message)


    @_when_enabled
    def write_message(self, message, noindent=False):
        if noindent:
            message = r"\noindent " + message
        self.__update_buffer(message)

    @_when_enabled
    def write_section(self, section_name, numbered=True):
        message = rf"\section{'' if numbered else '*'}{{{section_name}}}" + "\n\n"
        self.__update_buffer(message)

    @_when_enabled
    def write_subsection(self, subsection_name, numbered=True):
        message = rf"\subsection{'' if numbered else '*'}{{{subsection_name}}}" + "\n\n"
        self.__update_buffer(message)

    @_when_enabled
    def write_subsubsection(self, subsubsection_name, numbered=True):
        message = (
            rf"\subsubsection{'' if numbered else '*'}{{{subsubsection_name}}}" + "\n\n"
        )
        self.__update_buffer(message)

    @staticmethod
    def _as_column(value):
        if isinstance(value, (str, bytes)):
            return [value]
        try:
            return list(value)
        except TypeError:  # int, float, 0-d numpy array, ...
            return [value]

    @_when_enabled
    def write_table(
        self,
        dictionary: dict[str, float | int | str],
        caption: str,
        orientation_horizontal: bool = True,
        fit_width: bool = True,
        elements_alignement="auto",
    ):

        # Scalars (and strings) are one-element columns; shorter columns are padded with empty cells
        columns = {key: self._as_column(value) for key, value in dictionary.items()}
        max_len_dictionary_elements = max((len(col) for col in columns.values()), default=0)
        dictionary = {
            key: col + [""] * (max_len_dictionary_elements - len(col)) for key, col in columns.items()
        }
        all_keys = dictionary.keys()

        if elements_alignement == "auto":
            if orientation_horizontal:
                alignement = "c|"
                alignement = alignement + "c" * max_len_dictionary_elements
            else:
                alignement = "c|" * len(dictionary)
                alignement = alignement[:-1]  # remove last "|"
        else:
            alignement = elements_alignement

        if fit_width:
            resizing_start = "\n\t\t" + r"\resizebox{\textwidth}{!}{%"
            resizing_stop = "\n\t\t" + "}"
        else:
            resizing_start = ""
            resizing_stop = ""

        if orientation_horizontal:
            titles = ""

            row_end = r" \\" + "\n\t\t\t" + r"\hline"
            all_rows = ""
            for key, values in dictionary.items():
                all_rows = (
                    all_rows
                    + "\n\t\t\t"
                    + key
                    + " & "
                    + " & ".join([str(i) for i in values])
                    + row_end
                )
            all_rows = all_rows[:-len(row_end)]  # the last row closes the table ([:-14] also cut its last character)

        else:
            titles = "\n\t\t\t" + " & ".join(all_keys) + r" \\" + "\n\t\t\t" + r"\hline"

            all_rows = ""

            for i in range(max_len_dictionary_elements):
                all_rows = (
                    all_rows
                    + "\n\t\t\t"
                    + " & ".join([str(dictionary[key][i]) for key in all_keys])
                    + r" \\"
                )

        message = (
            "\n"
            + r"\begin{table}[!ht]"
            + "\n\t"
            + r"\centering"
            + resizing_start
            + "\n\t\t\t"
            + r"\begin{tabular}"
            + f"{{{alignement}}}"
            + "\n\t\t\t"
            + titles
            + all_rows
            + "\n\t\t\t"
            + "\n\t\t\t"
            + r"\end{tabular}%"
            + resizing_stop
            + "\n\t"
            + r"\caption{"
            + f"{caption}"
            + "}"
            + "\n"
            + r"\end{table}"
            + "\n"
        )
        self.__update_buffer(message)

    @_when_enabled
    def write_matrix(self, array2D, transpose=False, round_precision=None):
        
        if transpose:
            array2D = list(zip(*array2D))

        message = (
            "\n"
            + r"\["
            + r"\begin{pmatrix}"
            + r" \\ ".join([f"{' & '.join([f'{i}' if round_precision is None else f'{i:.{round_precision}f}' for i in row])}" for row in array2D])
            + r"\end{pmatrix}"
            + r"\]"
            + "\n\n"
        )
        self.__update_buffer(message)

    @staticmethod
    def _itemize_body(elements, depth=0):
        indent = "\t" * depth
        lines = [indent + r"\begin{itemize}"]
        for element in elements:
            if isinstance(element, (list, tuple)):
                lines.append(ReLogter._itemize_body(element, depth + 1))
            else:
                lines.append(f"{indent}\t" + rf"\item {element}")  # str() via the f-string
        lines.append(indent + r"\end{itemize}")
        return "\n".join(lines)

    @_when_enabled
    def write_itemize(self, *elements):
        message = "\n" + self._itemize_body(elements) + "\n"
        self.__update_buffer(message)

    def write_plot(
        self,
        fig: plt.Figure,  # pyright: ignore[reportPrivateImportUsage]
        centering: bool = True,
        caption: str = "",
        label: str = "",
        size: str | None = None,
        output_name: str = "plot",
        output_extension: str = "jpg",
        dpi: int = 300,
        use_cached: bool = False,
        tight_layout: bool = True,
        keep_open: bool = False,
    ):
        """Save fig into output_plots/ and reference it in the report. Returns the image path.

        keep_open leaves the figure alive so write_interactive_plot can show it."""

        if not self.enabled:
            plt.close(fig)  # like the real thing, the figure is consumed
            return None

        # Ensure directory exists        
        folder = Path(self.file_name).parent

        dir_path = folder / "output_plots"
        dir_path.mkdir(parents=True, exist_ok=True)

        # Deterministic name: the n-th write_plot call of this run with this output_name is <output_name>_<n>,
        # so use_cached maps plot #n to the file plot #n produced by a previous run.
        index = self._plot_counters.get(output_name, 0)
        self._plot_counters[output_name] = index + 1

        file_name = f"{output_name}_{index}.{output_extension}"
        plot_path = dir_path / file_name
        self._used_plot_files.add(file_name)

        if use_cached and plot_path.exists():
            if not keep_open:
                plt.close(fig)

        else:
            self._save_figure(fig, plot_path, dpi, tight_layout)
            if not keep_open:
                plt.close(fig)

        if size is None:
            size = r"width=\linewidth"

        message = (
            "\n"
            + r"\begin{figure}[H]"
            + "\n\t"
            + f"{r'\centering' if centering else ''}"
            + "\n\t\t"
            + rf"\includegraphics[{size}]{{{Path("output_plots", file_name).as_posix()}}}"
            # a \label only points at the right number if a \caption precedes it, so keep an empty caption then
            + (("\n\t\t" + rf"\caption{{{caption}}}") if caption or label else "")
            + (("\n\t" + rf"\label{{fig:{label}}}") if label else "")
            + "\n"
            + r"\end{figure}"
            + "\n\n"
        )
        self.__update_buffer(message)
        return plot_path

    def write_interactive_plot(self, fig, **plot_kwargs):
        """Like write_plot, but the figure stays open in a live window; its final state is saved on close.

        Accepts the same keyword arguments as write_plot (except use_cached/keep_open)."""
        if not self.enabled:
            plt.close(fig)
            return None

        for forbidden in ("use_cached", "keep_open"):
            plot_kwargs.pop(forbidden, None)

        plot_path = self.write_plot(fig, keep_open=True, **plot_kwargs)
        self._start_interactive_refresh(
            fig, plot_path, plot_kwargs.get("dpi", 300), plot_kwargs.get("tight_layout", True)
        )
        return plot_path

    @_when_enabled
    def close_document(self):
        if self.metadata:
            self.__update_buffer(self._metadata_latex())

        if not self.live_update:  # in live mode the file already ends with \end{document}
            self.__update_buffer("\n\n" + r"\end{document}")
            with open(f"{self.file_name}.tex", "w", encoding="utf-8") as f:
                print(f"{self.__output_string}", file=f)

    @staticmethod
    def _format_duration(seconds):
        if seconds < 60:
            return f"{seconds:.1f} s"
        minutes, secs = divmod(int(seconds), 60)
        hours, minutes = divmod(minutes, 60)
        return f"{hours} h {minutes:02d} min {secs:02d} s" if hours else f"{minutes} min {secs:02d} s"

    @staticmethod
    def _git_commit():
        """Short hash of HEAD for the repository of the running script, plus a note if it has uncommitted changes."""
        script = Path(sys.argv[0]).resolve() if sys.argv and sys.argv[0] else None
        directory = script.parent if script is not None and script.exists() else Path.cwd()

        def git(*args):
            return subprocess.run(
                ["git", "-C", str(directory), *args], capture_output=True, text=True, timeout=5, check=True
            ).stdout.strip()

        try:
            commit = git("rev-parse", "--short", "HEAD")
            dirty = bool(git("status", "--porcelain"))
        except (OSError, subprocess.SubprocessError):  # git missing, not a repository, no commits, timeout
            return "n/a (not a git repository)"
        return commit + (" (uncommitted changes)" if dirty else "")

    def _metadata_latex(self):
        try:
            user = getpass.getuser()
        except Exception:
            user = "unknown"

        rows = [
            ("Date", strftime("%Y-%m-%d %H:%M:%S")),
            ("Duration", self._format_duration(perf_counter() - self._start_time)),
            ("Host", socket.gethostname()),
            ("User", user),
            ("Python", f"{platform.python_version()} ({platform.python_implementation()})"),
            ("Git commit", self._git_commit()),
        ]
        body = (r" \\" + "\n").join(f"\t\\textbf{{{key}}} & {escape_latex(value, keep_math=False)}" for key, value in rows)

        return (
            "\n" + r"\newpage" + "\n\n"
            + r"\section*{Run information}" + "\n\n"
            + r"\begin{tabular}{ll}" + "\n" + body + "\n" + r"\end{tabular}" + "\n"
        )

    def __update_buffer(self, message, file_open_mode="a+"):
        if not self.live_update:
            self.__output_string = self.__output_string + message
            return

        # Live mode: the .tex on disk always ends with _LIVE_TAIL, so it is a complete, compilable document at any
        # moment. We remember where the tail starts and overwrite it, instead of scanning the file for it.
        # Binary + UTF-8 keeps byte offsets exact (no \n -> \r\n translation on Windows).
        path = f"{self.file_name}.tex"
        data = f"\n{message}".encode("utf-8")

        if file_open_mode == "w" or self._live_tail_offset is None or not os.path.exists(path):
            f = open(path, "wb")
            offset = 0
        else:
            f = open(path, "r+b")
            offset = self._live_tail_offset

        with f:
            f.seek(offset)
            f.truncate()
            f.write(data + _LIVE_TAIL)

        self._live_tail_offset = offset + len(data)

    @_when_enabled
    def compile_into_pdf(self):

        self.compile_error = None

        mode = "nonstopmode" if self.show_errors else "batchmode"

        # latexmk runs next to the .tex (-cd), so output_plots/ is found wherever the caller runs from
        tex = Path(f"{self.file_name}.tex").resolve()
        cmd = [
            "latexmk",
            "-pdf",
            "-cd",
            "-halt-on-error",
            f"-interaction={mode}",
            tex.name,
        ]

        result = subprocess.run(cmd, cwd=tex.parent, capture_output=True, text=True)

        if self.show_errors:
            print(result.stdout)
            print(result.stderr)

        if result.returncode != 0:
            self.compile_error = self._extract_latex_error(tex, result)
            raise RuntimeError(f"LaTeX compilation failed:\n{self.compile_error}")

        subprocess.run(
            ["latexmk", "-c", "-cd", tex.name],
            cwd=tex.parent,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )

        self._remove_unused_plots(tex.parent / "output_plots")

    @staticmethod
    def _extract_latex_error(tex, result):
        """Pull the first LaTeX error ('! ...' plus context) from the .log, else the tail of latexmk's output."""
        log = tex.with_suffix(".log")
        try:
            lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
            for i, line in enumerate(lines):
                if line.startswith("!"):
                    return "\n".join(lines[i : i + 6])
        except OSError:
            pass

        output = (result.stdout or "") + (result.stderr or "")
        tail = "\n".join(output.strip().splitlines()[-15:])
        return tail or "latexmk failed without output (is latexmk/LaTeX installed and on PATH?)"

    def _remove_unused_plots(self, plots_dir):
        """Delete the images in output_plots/ that this run's report doesn't reference (cached ones count as used)."""
        if not plots_dir.is_dir():
            return
        for f in plots_dir.iterdir():
            if f.is_file() and f.name not in self._used_plot_files:
                f.unlink()


class Minipage:
    def __init__(self, document: ReLogter, width):
        self.document = document
        self.set_width(width)

    def set_width(self, width):
        self.width = width

    def set_hfill(self):
        self.document.write_message(r"\hfill" + "\n")

    def __enter__(self):
        self.document.write_message(
            rf"\begin{{minipage}}{{{self.width}\textwidth}}" + "\n"
        )
        return self

    def __exit__(self, exc_type, exc, tb):
        self.document.write_message("\n" + r"\end{minipage}" + "\n")
        return False


class MailManager:
    def __init__(self):
        self.smtp_server = None
        self.port = None
        self.sender_email = None
        self.password = None

    def configure_mail_from_ini(self, config_file="credentials.ini"):
        config = configparser.ConfigParser()
    
        if not os.path.exists(config_file):
            raise FileNotFoundError(f"Could not find the configuration file: {config_file}")
            
        config.read(config_file)

        self.smtp_server = config["smtp"]["server"]
        self.port = config.getint("smtp", "port") 
        
        self.sender_email = config["auth"]["sender_email"]
        self.password = config["auth"]["password"]

        self.recipient_emails = self.parse_recipients(config["recipient"]["emails"])

        self.configure_mail(
            smtp_server=self.smtp_server,
            port=self.port,
            sender_email=self.sender_email,
            recipient_emails=self.recipient_emails,
            password=self.password
        )

    @staticmethod
    def parse_recipients(raw):
        """'a@x.com, b@y.com' and '[a@x.com, b@y.com]' (commas/semicolons/spaces, optional quotes) -> list."""
        return [e for e in re.split(r"[,;\s]+", raw.strip().strip("[]").replace('"', "").replace("'", "")) if e]

    def configure_mail(self, smtp_server, port, sender_email, recipient_emails, password):
        self.smtp_server = smtp_server
        self.port = port
        self.sender_email = sender_email
        self.recipient_emails = recipient_emails
        self.password = password

    def send_mail(self, recipient_emails, subject, body, attachment_path=None):
        """One SMTP connection, one message per recipient. Raises FileNotFoundError / RuntimeError on failure."""
        recipients = recipient_emails if isinstance(recipient_emails, list) else [recipient_emails]

        attachment = None
        if attachment_path:
            if not os.path.exists(attachment_path):
                raise FileNotFoundError(f"Attachment not found: {attachment_path}")
            with open(attachment_path, "rb") as f:
                attachment = MIMEBase("application", "octet-stream")
                attachment.set_payload(f.read())
            encoders.encode_base64(attachment)
            attachment.add_header("Content-Disposition", "attachment", filename=os.path.basename(attachment_path))

        try:
            with smtplib.SMTP(self.smtp_server, self.port) as server:
                server.starttls()
                server.login(self.sender_email, self.password)

                for recipient in recipients:
                    msg = MIMEMultipart()
                    msg["From"] = self.sender_email
                    msg["To"] = recipient
                    msg["Subject"] = subject
                    msg.attach(MIMEText(body, "plain"))
                    if attachment is not None:
                        msg.attach(attachment)

                    server.sendmail(self.sender_email, recipient, msg.as_string())
                    print(f"Report successfully sent to {recipient}! Object: {subject}")

        except (smtplib.SMTPException, OSError) as e:
            raise RuntimeError(f"Could not send e-mail via {self.smtp_server}:{self.port}: {e}") from e


class TelegramManager:
    """Minimal Telegram Bot API client (standard library only)."""

    API_BASE = "https://api.telegram.org"
    MAX_MESSAGE_CHARS = 4096  # Telegram's limit for a text message
    MAX_FILE_BYTES = 50 * 1024 * 1024  # Telegram's limit for files uploaded by bots

    def __init__(self):
        self.token = None
        self.chat_ids = []

    def configure_from_ini(self, config_file="credentials.ini"):
        config = configparser.ConfigParser()

        if not os.path.exists(config_file):
            raise FileNotFoundError(f"Could not find the configuration file: {config_file}")

        config.read(config_file)

        if "telegram" not in config:
            raise KeyError(f"No [telegram] section in {config_file} (see credentials_template.ini)")

        self.configure(config["telegram"]["token"].strip(), MailManager.parse_recipients(config["telegram"]["chat_ids"]))

    def configure(self, token, chat_ids):
        if not token:
            raise ValueError("Telegram bot token is empty")
        if not chat_ids:
            raise ValueError("No Telegram chat_ids configured")
        self.token = token
        self.chat_ids = [str(c) for c in chat_ids]

    def _call(self, method, fields, file_field=None, file_path=None, timeout=30):
        """POST to the Bot API; returns the parsed JSON, raises RuntimeError (the token is never put in the message)."""
        url = f"{self.API_BASE}/bot{self.token}/{method}"

        if file_path is None:
            body = urllib.parse.urlencode(fields).encode("utf-8")
            headers = {"Content-Type": "application/x-www-form-urlencoded"}
        else:
            boundary = uuid.uuid4().hex
            parts = []
            for name, value in fields.items():
                parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode("utf-8"))
            with open(file_path, "rb") as f:
                content = f.read()
            filename = os.path.basename(file_path)
            parts.append(
                (f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
                 "Content-Type: application/octet-stream\r\n\r\n").encode("utf-8") + content + b"\r\n"
            )
            parts.append(f"--{boundary}--\r\n".encode("utf-8"))
            body = b"".join(parts)
            headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}

        request = urllib.request.Request(url, data=body, headers=headers, method="POST")

        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = json.load(response)
        except urllib.error.HTTPError as e:  # Telegram explains the problem in the JSON body
            try:
                detail = json.load(e).get("description", e.reason)
            except Exception:
                detail = e.reason
            raise RuntimeError(f"Telegram {method} failed: {e.code} {detail}") from None
        except (urllib.error.URLError, OSError) as e:
            raise RuntimeError(f"Telegram {method} failed: {str(e).replace(self.token, '<token>')}") from None

        if not payload.get("ok"):
            raise RuntimeError(f"Telegram {method} failed: {payload.get('description', payload)}")
        return payload

    def _send_to_all(self, action):
        errors = []
        for chat_id in self.chat_ids:
            try:
                action(chat_id)
                print(f"Telegram message sent to {chat_id}")
            except RuntimeError as e:
                errors.append(f"chat {chat_id}: {e}")
        if errors:
            raise RuntimeError("; ".join(errors))

    def send_message(self, text):
        if len(text) > self.MAX_MESSAGE_CHARS:
            text = text[: self.MAX_MESSAGE_CHARS - 20] + "\n[...truncated]"
        self._send_to_all(lambda chat_id: self._call("sendMessage", {"chat_id": chat_id, "text": text}))

    def send_document(self, file_path, caption=""):
        if not os.path.exists(file_path):
            raise FileNotFoundError(f"File not found: {file_path}")
        if os.path.getsize(file_path) > self.MAX_FILE_BYTES:
            raise RuntimeError(f"{file_path} is larger than Telegram's 50 MB bot upload limit")
        self._send_to_all(
            lambda chat_id: self._call(
                "sendDocument", {"chat_id": chat_id, "caption": caption}, "document", file_path, timeout=120
            )
        )
