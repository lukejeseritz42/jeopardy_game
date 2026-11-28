import os
import random
import sys

import pandas as pd

from PySide6.QtWidgets import (
    QApplication,
    QInputDialog,
    QLabel,
    QGridLayout,
    QHBoxLayout,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QFontMetrics, QKeySequence, QShortcut

from buzzer_server import BuzzerServer
from final_jeopardy import FinalJeopardyPage
from final_support import parse_final_sheet
from clue_media import cell_text, media_from_row, scan_media
from pictures import ClueArt, PictureLabel, has_transparency


def app_dir():
    # Folder containing the .exe when frozen with PyInstaller, or the
    # folder containing this script when run normally.
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


EXCEL_FILE = os.path.join(app_dir(), "friendsgiving_boards.xlsx")

# After a wrong answer, the clue stays open and the next person in the
# buzz-in order (if anyone else buzzed) automatically becomes the active
# answerer. Set to False to end the clue and reveal the answer as soon as
# the first buzzer is wrong. (Daily Doubles always end after one attempt,
# regardless of this setting -- that's how the real game works.)
RESHOW_AFTER_INCORRECT = True

# Standard Daily Double rule: minimum wager, in dollars.
DAILY_DOUBLE_MIN_WAGER = 5

# Password for the host's phone. Join from your phone with the name
# "admin" and enter this to get a private view of each clue's question
# and answer (that phone is not a player). Change it! Leave it as ""
# to turn admin login off entirely.
ADMIN_PASSWORD = "Scylla123"

# Set True while testing to always make the second clue in each round
# the Daily Double, instead of a random one.
FORCE_DAILY_DOUBLE_FIRST = False

# --- Final Jeopardy (optional) -----------------------------------------
# Add a worksheet named "Final Jeopardy" to your workbook with the columns
# Category, Question, Answer (and optionally Alternates: extra accepted
# answers separated by |). Workbooks without that sheet play as before.
FINAL_SHEET_NAMES = ("final jeopardy", "final")

# The think music (put think_music.mp3 next to jeopardy.py / the exe). Its
# length is the time contestants get to write their response.
FINAL_MUSIC_FILE = os.path.join(app_dir(), "think_music.mp3")
FINAL_WAGER_SECONDS = 30
FINAL_ANSWER_SECONDS_FALLBACK = 32    # used if the mp3 can't be loaded

# How close (0-100) a written response must be to count as correct. The
# host can always override the grade during the reveal.
FINAL_MATCH_THRESHOLD = 80

# Real rules: only players with a positive score play Final Jeopardy.
FINAL_REQUIRES_POSITIVE_SCORE = True

# TESTING: skip every board and jump straight to Final Jeopardy. Players
# are given made-up starting scores (see apply_test_scores) so they can
# wager. Turn this back off for a real game!
BYPASS_BOARDS_FOR_TESTING = False

QUESTION_MAX_PX = 110
QUESTION_MIN_PX = 28
ANSWER_MAX_PX = 60
ANSWER_MIN_PX = 24


class LobbyPage(QWidget):
    """Shown before the game starts: QR code + live list of joined players."""

    def __init__(self, server, on_start):

        super().__init__()

        self.server = server
        self.on_start = on_start
        self.joined = {}   # client_id -> name

        layout = QVBoxLayout(self)
        layout.setContentsMargins(40, 30, 40, 30)
        layout.setSpacing(16)

        title = QLabel("Scan to join the game")
        title.setAlignment(Qt.AlignCenter)
        title.setStyleSheet("font-size:32px; font-weight:bold; color:#1e3a8a;")
        layout.addWidget(title)

        row = QHBoxLayout()

        self.qr_label = QLabel()
        self.qr_label.setAlignment(Qt.AlignCenter)
        self.qr_label.setPixmap(
            server.make_qr_pixmap().scaled(
                360, 360, Qt.KeepAspectRatio, Qt.SmoothTransformation
            )
        )
        row.addWidget(self.qr_label, stretch=1)

        right = QVBoxLayout()

        url_label = QLabel(server.join_url())
        url_label.setAlignment(Qt.AlignCenter)
        url_label.setStyleSheet("font-size:22px; color:#374151;")
        right.addWidget(url_label)

        hint = QLabel("Everyone must be on the same WiFi as this computer.")
        hint.setAlignment(Qt.AlignCenter)
        hint.setStyleSheet("font-size:16px; color:#6b7280;")
        right.addWidget(hint)

        players_title = QLabel("Players joined:")
        players_title.setStyleSheet("font-size:20px; font-weight:bold; margin-top:16px;")
        right.addWidget(players_title)

        self.player_list = QListWidget()
        self.player_list.setStyleSheet("font-size:20px;")
        right.addWidget(self.player_list, stretch=1)

        row.addLayout(right, stretch=1)

        layout.addLayout(row, stretch=1)

        self.start_button = QPushButton("Start Game")
        self.start_button.setEnabled(False)
        self.start_button.setStyleSheet("font-size:24px; font-weight:bold; padding:16px;")
        self.start_button.clicked.connect(self._start_clicked)
        layout.addWidget(self.start_button)

        server.player_joined.connect(self.add_player)
        server.player_left.connect(self.remove_player)

    def add_player(self, client_id, name):

        previous = self.joined.get(client_id)

        if previous is None:
            self.player_list.addItem(name)

        elif previous != name:
            # Same phone, new name -- update the existing row.
            for item in self.player_list.findItems(previous, Qt.MatchExactly)[:1]:
                item.setText(name)

        self.joined[client_id] = name

        self.start_button.setEnabled(len(self.joined) > 0)

    def remove_player(self, client_id):
        # Fired when a phone that had joined as a player logs in as the
        # host ("admin") instead -- it shouldn't be on the roster.
        name = self.joined.pop(client_id, None)

        if name is None:
            return

        for item in self.player_list.findItems(name, Qt.MatchExactly)[:1]:
            self.player_list.takeItem(self.player_list.row(item))

        self.start_button.setEnabled(len(self.joined) > 0)

    def _start_clicked(self):

        self.on_start(dict(self.joined))



class JeopardyGame(QMainWindow):

    def __init__(self):

        super().__init__()

        self.setWindowTitle("DIY Jeopardy")

        all_sheets = pd.read_excel(EXCEL_FILE, sheet_name=None)

        self.boards = {}
        self.final_data = None
        self.final_problem = None

        # Picture paths are relative to the workbook's folder.
        self.media_base = os.path.dirname(EXCEL_FILE)

        for sheet_name, frame in all_sheets.items():

            if str(sheet_name).strip().lower() in FINAL_SHEET_NAMES:
                self.final_data, self.final_problem = parse_final_sheet(
                    frame, self.media_base
                )
            else:
                self.boards[sheet_name] = frame

        # Look for missing pictures / unusable clues now, so they can be
        # reported before the game starts instead of mid-clue.
        self.media_problems = scan_media(
            all_sheets, self.media_base, check_alpha=has_transparency
        )

        self.board_names = list(self.boards.keys())
        self.board_index = 0

        self.scores = {}          # client_id -> int
        self.score_labels = {}    # client_id -> QLabel

        self.used = set()

        # Global across the whole game: who most recently scored points,
        # used to decide who wagers on the next Daily Double.
        self.last_scorer = None

        # Per-clue state
        self.clue = None
        self.question_shown = False
        self.current_buzzer = None   # client_id currently answering, or None
        self.answering = False
        self.clue_done = False
        self.awaiting_wager = False

        self.daily_double = None     # (category, value) chosen for this round

        self.server = BuzzerServer(admin_password=ADMIN_PASSWORD)
        self.server.start()

        self.server.buzz_order_changed.connect(self.on_buzz_order_changed)
        self.server.wager_submitted.connect(self.on_wager_submitted)

        self.setup_ui()
        self.setup_shortcuts()

        self.lobby = LobbyPage(self.server, self.start_game)
        self.stack.addWidget(self.lobby)
        self.stack.setCurrentWidget(self.lobby)

        self.final_page = None

        if self.final_data is not None:

            self.final_page = FinalJeopardyPage(
                self,
                self.final_data,
                music_path=FINAL_MUSIC_FILE,
                wager_seconds=FINAL_WAGER_SECONDS,
                fallback_answer_seconds=FINAL_ANSWER_SECONDS_FALLBACK,
                match_threshold=FINAL_MATCH_THRESHOLD,
                require_positive=FINAL_REQUIRES_POSITIVE_SCORE,
            )

            self.stack.addWidget(self.final_page)



    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def setup_ui(self):

        main = QWidget()
        self.setCentralWidget(main)

        layout = QVBoxLayout(main)
        layout.setContentsMargins(10, 10, 10, 10)
        self.main_layout = layout

        self.score_bar_container = QWidget()
        self.score_bar = QHBoxLayout(self.score_bar_container)
        layout.addWidget(self.score_bar_container)

        self.round_label = QLabel("")
        self.round_label.setAlignment(Qt.AlignCenter)
        self.round_label.setStyleSheet(
            "font-size:20px; font-weight:bold; color:#1e3a8a;"
        )
        layout.addWidget(self.round_label)

        # Everything else (lobby / board / clue) lives in a stack so we
        # can flip pages without tearing widgets down and rebuilding.
        self.stack = QStackedWidget()

        self.board_container = QWidget()
        self.board_layout = QGridLayout(self.board_container)
        self.board_layout.setSpacing(8)
        self.stack.addWidget(self.board_container)

        self.clue_page = self.build_clue_page()
        self.stack.addWidget(self.clue_page)

        layout.addWidget(self.stack, stretch=1)



    def build_clue_page(self):

        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(40, 20, 40, 20)

        self.clue_layout = lay

        self.clue_header = QLabel("")
        self.clue_header.setAlignment(Qt.AlignCenter)
        self.clue_header.setStyleSheet(
            "font-size:30px; font-weight:bold; color:#1e3a8a;"
        )
        lay.addWidget(self.clue_header)

        self.question_label = QLabel("")
        self.question_label.setWordWrap(True)
        self.question_label.setAlignment(Qt.AlignCenter)
        self.question_label.setSizePolicy(
            QSizePolicy.Ignored, QSizePolicy.Expanding
        )
        lay.addWidget(self.question_label, stretch=3)

        # Picture clues ("Who's that Pokemon?"): hidden for text-only clues.
        self.image_label = PictureLabel()
        self.image_label.setVisible(False)
        lay.addWidget(self.image_label, stretch=0)

        self.answer_label = QLabel("")
        self.answer_label.setWordWrap(True)
        self.answer_label.setAlignment(Qt.AlignCenter)
        self.answer_label.setSizePolicy(
            QSizePolicy.Ignored, QSizePolicy.Expanding
        )
        self.answer_label.setStyleSheet("color:#b45309;")
        lay.addWidget(self.answer_label, stretch=1)

        self.current_buzzer_label = QLabel("")
        self.current_buzzer_label.setAlignment(Qt.AlignCenter)
        self.current_buzzer_label.setStyleSheet(
            "font-size:26px; font-weight:bold; color:#166534;"
        )
        lay.addWidget(self.current_buzzer_label)

        self.hint_label = QLabel("")
        self.hint_label.setAlignment(Qt.AlignCenter)
        self.hint_label.setStyleSheet("font-size:18px; color:#6b7280;")
        lay.addWidget(self.hint_label)

        buttons = QHBoxLayout()

        self.btn_toggle_q = self.make_button("Hide Question (Space)", self.on_space)
        self.btn_reveal = self.make_button("Show Answer (Enter)", self.on_reveal)
        self.btn_correct = self.make_button("Correct (Y)", self.mark_correct)
        self.btn_incorrect = self.make_button("Incorrect (N)", self.mark_incorrect)
        self.btn_giveup = self.make_button("No One Got It (Esc)", self.give_up)
        self.btn_manual_wager = self.make_button(
            "Enter Wager for Them", self.manual_wager_entry
        )

        for b in (
            self.btn_toggle_q,
            self.btn_reveal,
            self.btn_correct,
            self.btn_incorrect,
            self.btn_giveup,
            self.btn_manual_wager,
        ):
            buttons.addWidget(b)

        lay.addLayout(buttons)

        for lbl in (self.clue_header, self.current_buzzer_label, self.hint_label):
            lbl.setWordWrap(True)
            lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

        return page



    def make_button(self, text, handler):

        button = QPushButton(text)
        button.setFocusPolicy(Qt.NoFocus)
        button.setStyleSheet("font-size:16px; padding:12px;")
        button.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        button.clicked.connect(handler)

        return button



    def setup_shortcuts(self):

        for keys, handler in (
            ("Space", self.on_space),
            ("Return", self.on_reveal),
            ("Enter", self.on_reveal),
            ("Y", self.mark_correct),
            ("N", self.mark_incorrect),
            ("Esc", self.give_up),
        ):
            shortcut = QShortcut(QKeySequence(keys), self)
            shortcut.setAutoRepeat(False)
            shortcut.activated.connect(handler)



    # ------------------------------------------------------------------
    # Game start
    # ------------------------------------------------------------------

    def start_game(self, joined_players):

        # Lock scoring to just the players who joined before kickoff, so
        # a late scanner can't rack up points that don't exist yet.
        self.scores = {client_id: 0 for client_id in joined_players}

        for client_id, name in joined_players.items():

            label = QLabel(f"{name}: $0")
            label.setAlignment(Qt.AlignCenter)
            label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
            label.setStyleSheet("font-size:24px; font-weight:bold;")

            self.score_labels[client_id] = label
            self.score_bar.addWidget(label)

        if self.media_problems:

            shown = self.media_problems[:12]
            hidden = len(self.media_problems) - len(shown)

            text = "\n".join(f"\u2022 {p}" for p in shown)

            if hidden > 0:
                text += f"\n...and {hidden} more"

            QMessageBox.warning(
                self,
                "Picture check",
                text + "\n\nThese clues may not display correctly.",
            )

        if self.final_problem:

            QMessageBox.warning(
                self,
                "Final Jeopardy",
                f"{self.final_problem}\n\nFinal Jeopardy will be skipped.",
            )

        skip_boards = BYPASS_BOARDS_FOR_TESTING or not self.board_names

        if skip_boards and self.final_page is not None:

            if BYPASS_BOARDS_FOR_TESTING:
                self.apply_test_scores()

            self.begin_final()

            return

        if not self.board_names:

            QMessageBox.critical(
                self, "No boards", "The workbook doesn't have any boards to play."
            )

            return

        if BYPASS_BOARDS_FOR_TESTING:

            QMessageBox.warning(
                self,
                "Testing",
                "BYPASS_BOARDS_FOR_TESTING is on, but the workbook has no usable "
                "Final Jeopardy sheet, so the boards will be played normally.",
            )

        self.load_board(self.board_index)

        self.stack.setCurrentWidget(self.board_container)



    # ------------------------------------------------------------------
    # Board
    # ------------------------------------------------------------------

    def clear_board(self):

        while self.board_layout.count():
            item = self.board_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()



    def load_board(self, index):

        self.clear_board()

        board_name = self.board_names[index]
        self.questions = self.boards[board_name]

        self.categories = list(self.questions["Category"].unique())
        self.values = sorted(int(v) for v in self.questions["Value"].unique())

        self.used = set()

        # Pick one clue on this round's board to be the Daily Double.
        cells = [
            (c, int(v))
            for c, v in zip(self.questions["Category"], self.questions["Value"])
        ]

        if FORCE_DAILY_DOUBLE_FIRST:
            self.daily_double = cells[1] if len(cells) > 1 else None
        else:
            self.daily_double = random.choice(cells) if cells else None

        self.round_label.setText(
            f"Round {index + 1} of {len(self.board_names)}: {board_name}"
        )

        for col, category in enumerate(self.categories):

            header = QLabel(str(category))
            header.setAlignment(Qt.AlignCenter)
            header.setWordWrap(True)
            header.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
            header.setStyleSheet(
                "background:#1e3a8a; color:white; font-size:22px; font-weight:bold;"
            )

            self.board_layout.addWidget(header, 0, col)
            self.board_layout.setColumnStretch(col, 1)

        for row, value in enumerate(self.values, start=1):

            self.board_layout.setRowStretch(row, 1)

            for col, category in enumerate(self.categories):

                button = QPushButton(f"${value}")
                button.setFocusPolicy(Qt.NoFocus)
                button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
                button.setStyleSheet("QPushButton { font-size:28px; font-weight:bold; }")

                button.clicked.connect(
                    lambda checked, c=category, v=value, b=button:
                    self.show_question(c, v, b)
                )

                self.board_layout.addWidget(button, row, col)



    # ------------------------------------------------------------------
    # Clue flow
    #
    #   1. Click a tile     -> big question shown, clue armed for buzzing
    #      (unless it's the Daily Double -- see below)
    #   2. First phone buzz -> question auto-hides, that player is shown
    #                          as "answering" -- no typing a name in
    #   3. Y / N            -> judge them; if wrong, whoever buzzed next
    #                          (if anyone) automatically becomes active
    #   4. Esc              -> nobody (left) got it: reveal question + answer
    #   5. Enter            -> back to the board once the clue is done
    #
    #   Daily Double: whoever scored last (or a random player, if no one
    #   has scored yet) gets a private wager prompt on their phone before
    #   the question is revealed. Only they get to answer -- no buzzing,
    #   and one wrong answer ends the clue.
    # ------------------------------------------------------------------

    def fit_font(self, text, max_w, max_h, max_px, min_px):

        font = QFont(self.font())
        font.setBold(True)

        for px in range(max_px, min_px - 1, -4):

            font.setPixelSize(px)

            rect = QFontMetrics(font).boundingRect(
                0, 0, max_w, 10000, Qt.TextWordWrap, text
            )

            if rect.height() <= max_h:
                break

        return font



    def prepare_clue_pictures(self):

        art = ClueArt(self.clue["media"])

        self.clue["art"] = art

        has_text = bool(self.clue["question"])

        # Picture-only clues don't need the (empty) question label.
        self.question_label.setVisible(has_text or not art.present)

        self.clue_layout.setStretchFactor(self.question_label, 1 if art.present else 3)
        self.clue_layout.setStretchFactor(self.image_label, 4 if art.present else 0)

        self.image_label.setVisible(art.present)
        self.image_label.clear_picture()



    def refresh_clue_picture(self):

        art = self.clue.get("art")

        if art is None or not art.present:
            return

        revealed = self.answer_shown_flag()

        # Hidden along with the question text when someone buzzes in; the
        # answer reveal always brings the (reveal) picture back.
        if revealed or (self.question_shown and not self.awaiting_wager):
            art.show_on(self.image_label, revealed=revealed)
        else:
            self.image_label.clear_picture()



    def fit_clue_fonts(self):

        if self.clue is None:
            return

        avail_w = max(self.stack.width() - 160, 400)
        avail_h = max(self.stack.height(), 400)

        # With a picture on screen the question text gets a smaller band.
        art = self.clue.get("art")
        pic = art is not None and art.present

        q_height = int(avail_h * (0.14 if pic else 0.5))
        q_max = 56 if pic else QUESTION_MAX_PX

        self.question_label.setFont(
            self.fit_font(self.clue["question"], avail_w, q_height, q_max, QUESTION_MIN_PX)
        )
        self.answer_label.setFont(
            self.fit_font(self.clue["answer"], avail_w, int(avail_h * 0.2), ANSWER_MAX_PX, ANSWER_MIN_PX)
        )



    def resizeEvent(self, event):

        super().resizeEvent(event)

        self.fit_clue_fonts()



    def show_question(self, category, value, button):

        key = (category, value)

        if key in self.used or self.clue is not None:
            return

        row = self.questions[
            (self.questions.Category == category) & (self.questions.Value == value)
        ]

        if row.empty:
            return

        question = cell_text(row.iloc[0]["Question"])
        answer = cell_text(row.iloc[0]["Answer"])
        media = media_from_row(row.iloc[0], self.media_base)

        self.used.add(key)
        button.setEnabled(False)
        button.setText("")

        is_daily_double = (key == self.daily_double)

        self.clue = {
            "category": category,
            "value": value,
            "question": question,
            "answer": answer,
            "media": media,
            "is_daily_double": is_daily_double,
        }

        self.current_buzzer = None
        self.answering = False
        self.clue_done = False
        self.awaiting_wager = False

        self.prepare_clue_pictures()

        self.fit_clue_fonts()

        self.stack.setCurrentWidget(self.clue_page)

        if is_daily_double:
            self.start_daily_double()
        else:
            self.clue_header.setText(f"{category}  \u2014  ${value}")
            self.question_shown = True
            self.server.arm()

        self.refresh_clue_ui()



    def start_daily_double(self):

        # Who wagers: whoever most recently scored, or -- if nobody has
        # scored yet -- a random player from the game.
        target_id = self.last_scorer if self.last_scorer in self.scores else None

        if target_id is None and self.scores:
            target_id = random.choice(list(self.scores.keys()))

        if target_id is None:
            # No players at all (shouldn't happen) -- fall back to a
            # normal clue rather than crash.
            self.clue["is_daily_double"] = False
            self.clue_header.setText(f"{self.clue['category']}  \u2014  ${self.clue['value']}")
            self.question_shown = True
            self.server.arm()
            return

        self.current_buzzer = target_id
        self.answering = False
        self.question_shown = False
        self.awaiting_wager = True

        min_wager = DAILY_DOUBLE_MIN_WAGER
        max_wager = max(self.scores.get(target_id, 0), max(self.values))

        self.clue["min_wager"] = min_wager
        self.clue["max_wager"] = max_wager

        self.clue_header.setText(f"Daily Double: {self.clue['category']}")

        self.server.request_wager(target_id, min_wager, max_wager, self.clue["category"])



    def on_wager_submitted(self, client_id, amount):

        if (
            self.clue is None
            or not self.clue.get("is_daily_double")
            or not self.awaiting_wager
            or client_id != self.current_buzzer
        ):
            return

        self.clue["value"] = amount

        self.clue_header.setText(
            f"Daily Double: {self.clue['category']}  \u2014  ${amount}"
        )

        self.awaiting_wager = False
        self.question_shown = True
        self.answering = True

        self.server.notify_wager_locked(client_id, amount)

        self.refresh_clue_ui()



    def manual_wager_entry(self):
        # Fallback for when a player's phone can't reach the server --
        # the host enters the wager on their behalf, same range rules.
        if self.clue is None or not self.awaiting_wager:
            return

        name = self.server.player_name(self.current_buzzer)
        min_wager = self.clue["min_wager"]
        max_wager = self.clue["max_wager"]

        amount, ok = QInputDialog.getInt(
            self,
            "Manual Wager",
            f"{name}'s wager (${min_wager}\u2013${max_wager}):",
            min_wager,
            min_wager,
            max_wager,
        )

        if ok:
            self.on_wager_submitted(self.current_buzzer, amount)



    def refresh_clue_ui(self):

        if self.clue is None:
            return

        self.push_admin_state()

        self.refresh_clue_picture()

        if self.awaiting_wager:

            name = self.server.player_name(self.current_buzzer)

            self.question_label.setText("")
            self.answer_label.setVisible(False)
            self.current_buzzer_label.setText(f"Waiting on {name}'s wager...")
            self.hint_label.setText(
                f"Daily Double  \u2022  wager ${self.clue['min_wager']}"
                f"\u2013${self.clue['max_wager']}"
            )

            for b in (
                self.btn_toggle_q,
                self.btn_reveal,
                self.btn_correct,
                self.btn_incorrect,
                self.btn_giveup,
            ):
                b.setEnabled(False)

            self.btn_manual_wager.setVisible(True)
            self.btn_manual_wager.setEnabled(True)

            return

        self.btn_manual_wager.setVisible(False)
        self.btn_manual_wager.setEnabled(False)

        self.question_label.setText(self.clue["question"] if self.question_shown else "")
        self.answer_label.setText(self.clue["answer"])
        self.answer_label.setVisible(self.answer_shown_flag())

        if self.current_buzzer:
            name = self.server.player_name(self.current_buzzer)
            self.current_buzzer_label.setText(f"Answering: {name}")
        else:
            self.current_buzzer_label.setText("")

        active = not self.clue_done
        can_judge = active and self.answering

        self.btn_toggle_q.setEnabled(active)
        self.btn_toggle_q.setText(
            "Hide Question (Space)" if self.question_shown else "Show Question (Space)"
        )

        self.btn_reveal.setEnabled(active and not self.answer_shown_flag())
        self.btn_correct.setEnabled(can_judge)
        self.btn_incorrect.setEnabled(can_judge)

        self.btn_giveup.setText(
            "Back to Board (Esc)" if self.clue_done else "No One Got It (Esc)"
        )

        if self.clue_done:
            hint = "Enter or Esc: back to the board"
        elif self.clue.get("is_daily_double"):
            hint = "Y: correct  \u2022  N: incorrect  \u2022  Enter: show answer"
        elif self.answering:
            hint = "Y: correct  \u2022  N: incorrect (next buzzer takes over)  \u2022  Enter: show answer"
        else:
            hint = "Waiting for a buzz-in  \u2022  Esc: no one got it"

        self.hint_label.setText(hint)



    def push_admin_state(self):

        # Mirror the current clue (question + answer + status) to any
        # logged-in host phone.
        if self.clue is None:
            self.server.set_admin_state({"type": "admin_state", "active": False})
            return

        name = (
            self.server.player_name(self.current_buzzer)
            if self.current_buzzer
            else ""
        )

        if self.awaiting_wager:
            status = (
                f"Waiting on {name}'s wager "
                f"(${self.clue['min_wager']}-${self.clue['max_wager']})"
            )
        elif self.clue_done:
            status = "Clue finished"
        elif self.answering:
            status = f"Answering: {name}"
        elif self.clue.get("is_daily_double"):
            status = "Daily Double"
        else:
            status = "Waiting for a buzz-in"

        self.server.set_admin_state({
            "type": "admin_state",
            "active": True,
            "daily_double": bool(self.clue.get("is_daily_double")),
            "category": str(self.clue["category"]),
            "value": int(self.clue["value"]),
            "question": self.clue["question"] or "(picture clue)",
            "answer": self.clue["answer"],
            "status": status,
        })



    def answer_shown_flag(self):

        return getattr(self, "_answer_shown", False)



    def set_answer_shown(self, value):

        self._answer_shown = value



    def on_buzz_order_changed(self, queue):

        # queue is [(client_id, name), ...] ordered by buzz time, already
        # excluding anyone who's been ruled wrong on this clue. Doesn't
        # apply during a Daily Double -- only the wagerer can answer.
        if self.clue is None or self.clue_done or self.clue.get("is_daily_double"):
            return

        if not self.answering and queue:

            self.current_buzzer, _ = queue[0]
            self.answering = True
            self.question_shown = False

            self.refresh_clue_ui()



    def on_space(self):

        if self.final_active():
            self.final_page.handle_space()
            return

        if self.clue is None or self.clue_done or self.awaiting_wager:
            return

        self.question_shown = not self.question_shown
        self.refresh_clue_ui()



    def on_reveal(self):

        if self.clue is None or self.awaiting_wager:
            return

        if self.clue_done:
            self.close_clue()
            return

        self.set_answer_shown(True)
        self.refresh_clue_ui()



    def give_up(self):

        if self.clue is None or self.awaiting_wager:
            return

        if self.clue_done:
            self.close_clue()
            return

        self.server.disarm()

        self.question_shown = True
        self.set_answer_shown(True)
        self.clue_done = True
        self.answering = False
        self.current_buzzer = None

        self.refresh_clue_ui()



    def mark_correct(self):

        if self.final_active():
            self.final_page.handle_override(True)
            return

        if not self.answering or self.clue_done:
            return

        self.scores[self.current_buzzer] += self.clue["value"]
        self.update_score_label(self.current_buzzer)

        self.last_scorer = self.current_buzzer

        self.server.disarm()
        self.close_clue()



    def mark_incorrect(self):

        if self.final_active():
            self.final_page.handle_override(False)
            return

        if not self.answering or self.clue_done:
            return

        self.scores[self.current_buzzer] -= self.clue["value"]
        self.update_score_label(self.current_buzzer)

        wrong_id = self.current_buzzer

        self.answering = False
        self.current_buzzer = None

        # A Daily Double only gets one attempt, no matter what
        # RESHOW_AFTER_INCORRECT says.
        if self.clue.get("is_daily_double") or not RESHOW_AFTER_INCORRECT:

            self.server.disarm()
            self.question_shown = True
            self.set_answer_shown(True)
            self.clue_done = True

            self.refresh_clue_ui()

        else:

            # exclude() re-emits the buzz queue; on_buzz_order_changed
            # will promote the next person in line, if there is one.
            self.server.exclude(wrong_id)

            self.refresh_clue_ui()



    def close_clue(self):

        self.clue = None
        self.set_answer_shown(False)

        self.push_admin_state()

        self.stack.setCurrentWidget(self.board_container)

        self.check_board_complete()



    def check_board_complete(self):

        total_cells = len(self.categories) * len(self.values)

        if len(self.used) < total_cells:
            return

        if self.board_index + 1 < len(self.board_names):

            next_name = self.board_names[self.board_index + 1]

            move_on = QMessageBox.question(
                self,
                "Round Complete",
                f"That's every clue in this round!\n\n"
                f"Move on to the next round ({next_name})?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes,
            )

            if move_on == QMessageBox.Yes:
                self.board_index += 1
                self.load_board(self.board_index)

        else:

            if self.final_page is not None:
                self.begin_final()
                return

            standings = "\n".join(
                f"{self.server.player_name(cid)}: ${score}"
                for cid, score in sorted(
                    self.scores.items(), key=lambda kv: kv[1], reverse=True
                )
            )

            QMessageBox.information(
                self,
                "Game Over",
                f"That was the final round!\n\nFinal scores:\n\n{standings}",
            )



    def final_active(self):

        return self.final_page is not None and self.final_page.stage is not None



    def begin_final(self):

        self.clue = None

        self.final_page.begin()



    def apply_test_scores(self):
        # Only used when BYPASS_BOARDS_FOR_TESTING is on: distinct, positive
        # scores so every phone can wager and the reveal order is obvious.
        for i, client_id in enumerate(self.scores):

            self.scores[client_id] = 1000 + 700 * i

            self.update_score_label(client_id)



    def update_score_label(self, client_id):

        name = self.server.player_name(client_id)
        label = self.score_labels.get(client_id)

        if label is not None:
            label.setText(f"{name}: ${self.scores[client_id]}")




if __name__ == "__main__":

    app = QApplication(sys.argv)

    window = JeopardyGame()
    window.showMaximized()

    sys.exit(app.exec())
