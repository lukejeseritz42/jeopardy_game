import sys
import pandas as pd
import os

def app_dir():
    # Folder containing the .exe when frozen, or the script when run normally
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))

EXCEL_FILE = os.path.join(app_dir(), "run2.xlsx")

from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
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


EXCEL_FILE = "run2.xlsx"

# After a wrong answer, put the question back up so someone else can buzz
# in (like real Jeopardy). Set to False to end the clue and reveal the
# answer right after the first incorrect response.
RESHOW_AFTER_INCORRECT = True

# The clue text is auto-shrunk from the max size until it fits on screen.
QUESTION_MAX_PX = 110
QUESTION_MIN_PX = 28
ANSWER_MAX_PX = 60
ANSWER_MIN_PX = 24


class JeopardyGame(QMainWindow):

    def __init__(self, players):
        super().__init__()

        self.setWindowTitle("DIY Jeopardy")
        self.showMaximized()

        # Read every sheet in the workbook. Each sheet is treated as
        # one "board" / round, played in the order the sheets appear
        # in the file.
        self.boards = pd.read_excel(EXCEL_FILE, sheet_name=None)
        self.board_names = list(self.boards.keys())
        self.board_index = 0

        self.scores = {
            player: 0 for player in players
        }

        self.used = set()
        self.score_labels = {}

        # State of the clue that is currently on screen (None = on board)
        self.clue = None
        self.question_shown = False
        self.buzzed = False
        self.answer_shown = False
        self.clue_done = False

        self.setup_ui()
        self.setup_shortcuts()
        self.load_board(self.board_index)



    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def setup_ui(self):

        main = QWidget()
        self.setCentralWidget(main)

        layout = QVBoxLayout(main)

        layout.setContentsMargins(10,10,10,10)

        self.main_layout = layout


        # Scoreboard
        score_bar = QHBoxLayout()

        for team in self.scores:

            label = QLabel(
                f"{team}: $0"
            )

            label.setAlignment(
                Qt.AlignCenter
            )

            label.setSizePolicy(
                QSizePolicy.Expanding,
                QSizePolicy.Expanding
            )

            label.setStyleSheet(
                """
                font-size:24px;
                font-weight:bold;
                """
            )

            self.score_labels[team] = label

            score_bar.addWidget(label)


        layout.addLayout(score_bar)


        # Round indicator
        self.round_label = QLabel("")

        self.round_label.setAlignment(
            Qt.AlignCenter
        )

        self.round_label.setStyleSheet(
            """
            font-size:20px;
            font-weight:bold;
            color:#1e3a8a;
            """
        )

        layout.addWidget(self.round_label)


        # The area under the scoreboard flips between two pages:
        #   page 0 = the Jeopardy board
        #   page 1 = the full-size clue view
        self.stack = QStackedWidget()

        # Jeopardy Board lives in its own container so we can tear
        # it down and rebuild it whenever we move to the next sheet.
        self.board_container = QWidget()

        self.board_layout = QGridLayout(self.board_container)

        self.board_layout.setSpacing(8)

        self.stack.addWidget(self.board_container)

        self.clue_page = self.build_clue_page()

        self.stack.addWidget(self.clue_page)

        layout.addWidget(
            self.stack,
            stretch=1
        )



    def build_clue_page(self):

        page = QWidget()

        lay = QVBoxLayout(page)

        lay.setContentsMargins(40, 20, 40, 20)


        # "CATEGORY - $400"
        self.clue_header = QLabel("")

        self.clue_header.setAlignment(
            Qt.AlignCenter
        )

        self.clue_header.setStyleSheet(
            """
            font-size:30px;
            font-weight:bold;
            color:#1e3a8a;
            """
        )

        lay.addWidget(self.clue_header)


        # The big question text
        self.question_label = QLabel("")

        self.question_label.setWordWrap(True)

        self.question_label.setAlignment(
            Qt.AlignCenter
        )

        self.question_label.setSizePolicy(
            QSizePolicy.Expanding,
            QSizePolicy.Expanding
        )

        lay.addWidget(
            self.question_label,
            stretch=3
        )


        # The answer (hidden until revealed)
        self.answer_label = QLabel("")

        self.answer_label.setWordWrap(True)

        self.answer_label.setAlignment(
            Qt.AlignCenter
        )

        self.answer_label.setSizePolicy(
            QSizePolicy.Expanding,
            QSizePolicy.Expanding
        )

        self.answer_label.setStyleSheet(
            """
            color:#b45309;
            """
        )

        lay.addWidget(
            self.answer_label,
            stretch=1
        )


        # Little key-hint line for the host
        self.hint_label = QLabel("")

        self.hint_label.setAlignment(
            Qt.AlignCenter
        )

        self.hint_label.setStyleSheet(
            """
            font-size:18px;
            color:#6b7280;
            """
        )

        lay.addWidget(self.hint_label)


        # Clickable versions of every keyboard action
        buttons = QHBoxLayout()

        self.btn_toggle_q = self.make_button(
            "Hide Question (Space)",
            self.on_space
        )

        self.btn_reveal = self.make_button(
            "Show Answer (Enter)",
            self.on_reveal
        )

        self.btn_correct = self.make_button(
            "Correct (Y)",
            self.mark_correct
        )

        self.btn_incorrect = self.make_button(
            "Incorrect (N)",
            self.mark_incorrect
        )

        self.btn_giveup = self.make_button(
            "No One Got It (Esc)",
            self.give_up
        )

        for b in (
            self.btn_toggle_q,
            self.btn_reveal,
            self.btn_correct,
            self.btn_incorrect,
            self.btn_giveup,
        ):
            buttons.addWidget(b)

        lay.addLayout(buttons)

        return page



    def make_button(self, text, handler):

        button = QPushButton(text)

        # Buttons must never take keyboard focus, otherwise pressing
        # Space would "click" whichever one happens to be focused.
        button.setFocusPolicy(Qt.NoFocus)

        button.setStyleSheet(
            """
            font-size:20px;
            padding:12px;
            """
        )

        button.clicked.connect(handler)

        return button



    def setup_shortcuts(self):

        # Window-level shortcuts: they only fire while this window is
        # active, so they are ignored while a dialog is open.
        for keys, handler in (
            ("Space", self.on_space),
            ("Return", self.on_reveal),
            ("Enter", self.on_reveal),
            ("Y", self.mark_correct),
            ("N", self.mark_incorrect),
            ("Esc", self.give_up),
        ):

            shortcut = QShortcut(
                QKeySequence(keys),
                self
            )

            shortcut.setAutoRepeat(False)

            shortcut.activated.connect(handler)



    # ------------------------------------------------------------------
    # Board
    # ------------------------------------------------------------------

    def clear_board(self):

        # Remove every widget currently in the board grid so a new
        # round's categories/values can be laid out from scratch.
        while self.board_layout.count():

            item = self.board_layout.takeAt(0)

            widget = item.widget()

            if widget is not None:
                widget.deleteLater()



    def load_board(self, index):

        self.clear_board()

        board_name = self.board_names[index]

        self.questions = self.boards[board_name]

        self.categories = list(
            self.questions["Category"].unique()
        )

        self.values = sorted(
            self.questions["Value"].unique()
        )

        self.used = set()

        self.round_label.setText(
            f"Round {index + 1} of {len(self.board_names)}: {board_name}"
        )


        for col, category in enumerate(self.categories):

            header = QLabel(category)

            header.setAlignment(
                Qt.AlignCenter
            )

            header.setSizePolicy(
                QSizePolicy.Expanding,
                QSizePolicy.Expanding
            )

            header.setStyleSheet(
                """
                background:#1e3a8a;
                color:white;
                font-size:22px;
                font-weight:bold;
                """
            )

            self.board_layout.addWidget(
                header,
                0,
                col
            )

            self.board_layout.setColumnStretch(
                col,
                1
            )


        for row, value in enumerate(
            self.values,
            start=1
        ):

            self.board_layout.setRowStretch(
                row,
                1
            )

            for col, category in enumerate(
                self.categories
            ):

                button = QPushButton(
                    f"${value}"
                )

                button.setFocusPolicy(
                    Qt.NoFocus
                )

                button.setSizePolicy(
                    QSizePolicy.Expanding,
                    QSizePolicy.Expanding
                )

                button.setStyleSheet(
                    """
                    QPushButton {
                        font-size:28px;
                        font-weight:bold;
                    }
                    """
                )


                button.clicked.connect(
                    lambda checked,
                    c=category,
                    v=value,
                    b=button:
                    self.show_question(c,v,b)
                )


                self.board_layout.addWidget(
                    button,
                    row,
                    col
                )



    # ------------------------------------------------------------------
    # Clue flow
    #
    #   1. Click a tile      -> big question is shown, answer hidden
    #   2. Space             -> question hides (someone buzzed in)
    #   3. Enter (optional)  -> reveal the answer to the host / room
    #   4. Y or N            -> mark correct / incorrect, pick who
    #      Esc               -> nobody got it: show question + answer
    #
    #   Space again while buzzed brings the question back if a player
    #   asks to hear it again.
    # ------------------------------------------------------------------

    def fit_font(self, text, max_w, max_h, max_px, min_px):

        # Largest bold font (stepping down) whose wrapped text fits in
        # max_w x max_h.
        font = QFont(self.font())

        font.setBold(True)

        for px in range(max_px, min_px - 1, -4):

            font.setPixelSize(px)

            rect = QFontMetrics(font).boundingRect(
                0,
                0,
                max_w,
                10000,
                Qt.TextWordWrap,
                text
            )

            if rect.height() <= max_h:
                break

        return font



    def show_question(
        self,
        category,
        value,
        button
    ):

        key = (
            category,
            value
        )

        if key in self.used:
            return

        if self.clue is not None:
            return


        row = self.questions[
            (self.questions.Category == category)
            &
            (self.questions.Value == value)
        ]

        if row.empty:
            return


        question = str(row.iloc[0]["Question"])
        answer = str(row.iloc[0]["Answer"])


        self.used.add(key)

        button.setEnabled(False)

        button.setText("")


        self.clue = {
            "category": category,
            "value": value,
            "question": question,
            "answer": answer,
        }

        self.question_shown = True
        self.buzzed = False
        self.answer_shown = False
        self.clue_done = False


        # Size the text to the space we actually have
        avail_w = max(self.stack.width() - 160, 400)
        avail_h = max(self.stack.height(), 400)

        self.question_label.setFont(
            self.fit_font(
                question,
                avail_w,
                int(avail_h * 0.5),
                QUESTION_MAX_PX,
                QUESTION_MIN_PX
            )
        )

        self.answer_label.setFont(
            self.fit_font(
                answer,
                avail_w,
                int(avail_h * 0.2),
                ANSWER_MAX_PX,
                ANSWER_MIN_PX
            )
        )

        self.clue_header.setText(
            f"{category}  \u2014  ${value}"
        )

        self.stack.setCurrentWidget(
            self.clue_page
        )

        self.refresh_clue_ui()



    def refresh_clue_ui(self):

        if self.clue is None:
            return

        self.question_label.setText(
            self.clue["question"] if self.question_shown else ""
        )

        self.answer_label.setText(
            self.clue["answer"]
        )

        self.answer_label.setVisible(
            self.answer_shown
        )

        active = not self.clue_done

        can_judge = active and self.buzzed

        self.btn_toggle_q.setEnabled(active)

        self.btn_toggle_q.setText(
            "Hide Question (Space)"
            if self.question_shown
            else "Show Question (Space)"
        )

        self.btn_reveal.setEnabled(
            active and not self.answer_shown
        )

        self.btn_correct.setEnabled(can_judge)

        self.btn_incorrect.setEnabled(can_judge)

        self.btn_giveup.setText(
            "Back to Board (Enter / Esc)"
            if self.clue_done
            else "No One Got It (Esc)"
        )

        if self.clue_done:

            hint = "Enter or Esc: back to the board"

        elif not self.buzzed:

            hint = (
                "Waiting for a buzz  \u2022  Space: hide question once "
                "someone buzzes in  \u2022  Esc: no one got it"
            )

        else:

            hint = (
                "Y: correct  \u2022  N: incorrect  \u2022  Enter: show "
                "answer  \u2022  Space: show question again"
            )

        self.hint_label.setText(hint)



    def on_space(self):

        if self.clue is None or self.clue_done:
            return

        self.question_shown = not self.question_shown

        if not self.question_shown:
            self.buzzed = True

        self.refresh_clue_ui()



    def on_reveal(self):

        if self.clue is None:
            return

        if self.clue_done:
            self.close_clue()
            return

        self.answer_shown = True

        self.refresh_clue_ui()



    def give_up(self):

        # Esc: nobody got it (or we're done looking at the result)
        if self.clue is None:
            return

        if self.clue_done:
            self.close_clue()
            return

        self.question_shown = True
        self.answer_shown = True
        self.clue_done = True

        self.refresh_clue_ui()



    def pick_team(self, title, prompt):

        teams = list(self.scores.keys())

        if len(teams) == 1:
            return teams[0]

        team, ok = QInputDialog.getItem(
            self,
            title,
            prompt,
            teams,
            0,
            False
        )

        return team if ok else None



    def can_judge(self):

        return (
            self.clue is not None
            and self.buzzed
            and not self.clue_done
        )



    def mark_correct(self):

        if not self.can_judge():
            return

        team = self.pick_team(
            "Correct Player",
            "Who got it right?"
        )

        if team is None:
            return

        self.scores[team] += self.clue["value"]

        self.update_scores()

        self.close_clue()



    def mark_incorrect(self):

        if not self.can_judge():
            return

        team = self.pick_team(
            "Incorrect Player",
            "Who loses points?"
        )

        if team is None:
            return

        self.scores[team] -= self.clue["value"]

        self.update_scores()


        if RESHOW_AFTER_INCORRECT and not self.answer_shown:

            # Put the question back up so someone else can buzz in
            self.buzzed = False
            self.question_shown = True

        else:

            self.question_shown = True
            self.answer_shown = True
            self.clue_done = True

        self.refresh_clue_ui()



    def close_clue(self):

        self.clue = None

        self.stack.setCurrentWidget(
            self.board_container
        )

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
                QMessageBox.Yes
            )

            if move_on == QMessageBox.Yes:
                self.board_index += 1
                self.load_board(self.board_index)

        else:

            standings = "\n".join(
                f"{team}: ${score}"
                for team, score in sorted(
                    self.scores.items(),
                    key=lambda kv: kv[1],
                    reverse=True
                )
            )

            QMessageBox.information(
                self,
                "Game Over",
                f"That was the final round!\n\nFinal scores:\n\n{standings}"
            )



    def update_scores(self):

        for team, score in self.scores.items():

            self.score_labels[team].setText(
                f"{team}: ${score}"
            )




def get_players():

    players = []

    for i in range(1,5):

        name, ok = QInputDialog.getText(
            None,
            "Players",
            f"Enter player/team {i} name (Cancel/blank to stop):"
        )

        if not ok or not name.strip():
            break

        players.append(
            name.strip()
        )


    if not players:
        players = ["Player 1"]


    return players




if __name__ == "__main__":

    app = QApplication(sys.argv)

    players = get_players()

    window = JeopardyGame(players)

    window.show()

    sys.exit(app.exec())