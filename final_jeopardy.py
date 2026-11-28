"""
Final Jeopardy for DIY Jeopardy.

Flow (host presses Space where noted):

  intro           category on screen                       -> Space
  wagering        30s countdown on the main screen AND phones
  answering       question on screen, phones take a written response
                  while think_music.mp3 plays (its length = the timer)
  closed          "Time's up!"                             -> Space
  reveal_score    a player's score going in                -> Space
  reveal_answer   question, correct answer, their response, auto-grade
                  (Y / N to override)                      -> Space
  reveal_total    wager applied, new total                 -> Space
  ... repeats for each player, lowest score first ...
  chart           everyone's final scores side by side     -> Space
  winner          the winner
"""

import html
import math
import os
import time

from PySide6.QtCore import QEasingCurve, QRectF, Qt, QTimer, QUrl, QVariantAnimation
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
except ImportError:  # the game still works, just without the think music
    QAudioOutput = None
    QMediaPlayer = None

from final_support import grade_answer
from pictures import ClueArt, PictureLabel


# How long to keep listening after a countdown reaches zero, so a phone's
# last-second auto-submit still makes it in.
GRACE_MS = 2000

# Stages where Space (or the Next button) does something.
ADVANCE_STAGES = (
    "intro",
    "closed",
    "reveal_score",
    "reveal_answer",
    "reveal_total",
    "chart",
)


def money(amount):

    amount = int(round(amount))

    return ("-" if amount < 0 else "") + "$" + f"{abs(amount):,}"



class ScoreChart(QWidget):
    """Side-by-side bar chart of final scores, drawn with QPainter."""

    def __init__(self):

        super().__init__()

        self.entries = []      # [(name, score)] highest first
        self.progress = 1.0

        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)

        self.anim = QVariantAnimation(self)
        self.anim.setStartValue(0.0)
        self.anim.setEndValue(1.0)
        self.anim.setDuration(1800)
        self.anim.setEasingCurve(QEasingCurve.OutCubic)
        self.anim.valueChanged.connect(self._on_anim)

    def set_entries(self, entries):

        self.entries = sorted(entries, key=lambda e: e[1], reverse=True)
        self.progress = 0.0

        self.anim.stop()
        self.anim.start()

        self.update()

    def _on_anim(self, value):

        self.progress = float(value)
        self.update()

    def paintEvent(self, event):

        if not self.entries:
            return

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        w, h = self.width(), self.height()
        n = len(self.entries)
        slot = w / n
        bar_w = min(slot * 0.6, 240)

        name_h = 70
        label_h = 50
        plot_top = 10
        plot_bottom = h - name_h
        usable = max(plot_bottom - plot_top - 2 * label_h, 20)

        max_pos = max([s for _, s in self.entries if s > 0] + [1])
        max_neg = max([-s for _, s in self.entries if s < 0] + [0])

        unit = usable / (max_pos + max_neg)
        baseline = plot_top + label_h + max_pos * unit

        top_score = max(s for _, s in self.entries)

        score_font = QFont()
        score_font.setBold(True)
        score_font.setPixelSize(int(max(16, min(40, slot * 0.16))))

        name_font = QFont()
        name_font.setBold(True)
        name_font.setPixelSize(int(max(14, min(30, slot * 0.12))))

        text_color = self.palette().windowText().color()

        p.setPen(QPen(QColor("#9ca3af"), 2))
        p.drawLine(0, int(baseline), w, int(baseline))

        for i, (name, score) in enumerate(self.entries):

            cx = slot * i + slot / 2
            bar_h = abs(score) * unit * self.progress

            if score >= 0:
                rect = QRectF(cx - bar_w / 2, baseline - bar_h, bar_w, bar_h)
                label_rect = QRectF(cx - slot / 2, rect.top() - label_h, slot, label_h)
            else:
                rect = QRectF(cx - bar_w / 2, baseline, bar_w, bar_h)
                label_rect = QRectF(cx - slot / 2, rect.bottom(), slot, label_h)

            if score < 0:
                color = QColor("#ef4444")
            elif score == top_score:
                color = QColor("#f2c94c")
            else:
                color = QColor("#3b82f6")

            p.setPen(Qt.NoPen)
            p.setBrush(color)
            p.drawRoundedRect(rect, 6, 6)

            p.setFont(score_font)
            p.setPen(text_color)
            p.drawText(label_rect, Qt.AlignCenter, money(score * self.progress))

            p.setFont(name_font)
            elided = QFontMetrics(name_font).elidedText(
                name, Qt.ElideRight, int(slot - 10)
            )
            name_rect = QRectF(cx - slot / 2, plot_bottom + 8, slot, name_h - 8)
            p.drawText(name_rect, Qt.AlignHCenter | Qt.AlignTop, elided)

        p.end()



class FinalJeopardyPage(QWidget):

    def __init__(
        self,
        game,
        data,
        music_path,
        wager_seconds,
        fallback_answer_seconds,
        match_threshold,
        require_positive,
    ):

        super().__init__()

        self.game = game
        self.server = game.server
        self.data = data
        self.art = ClueArt(data["media"])
        self.music_path = music_path
        self.wager_seconds = wager_seconds
        self.fallback_answer_seconds = fallback_answer_seconds
        self.match_threshold = match_threshold
        self.require_positive = require_positive

        self.stage = None            # None until begin() is called

        self.eligible = {}           # client_id -> max wager
        self.initial = {}            # client_id -> score going in
        self.wagers = {}
        self.answers = {}
        self.verdicts = {}           # client_id -> True/False (current grade)
        self.similarity = {}
        self.overridden = set()
        self.order = []              # reveal order, lowest score first
        self.reveal_index = 0

        self.deadline = 0.0
        self.countdown_done = False
        self._cd_color = None

        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self._tick)

        self.music = None
        self.audio = None

        self._build_ui()
        self._init_music()



    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------

    def _build_ui(self):

        lay = QVBoxLayout(self)
        lay.setContentsMargins(40, 20, 40, 20)

        self.page_layout = lay

        self.title_label = QLabel("")
        self.title_label.setAlignment(Qt.AlignCenter)
        self.title_label.setWordWrap(True)
        self.title_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.title_label.setStyleSheet(
            "font-size:34px; font-weight:bold; color:#1e3a8a;"
        )
        lay.addWidget(self.title_label)

        self.countdown_label = QLabel("")
        self.countdown_label.setAlignment(Qt.AlignCenter)
        self.countdown_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        lay.addWidget(self.countdown_label)

        self.body_label = QLabel("")
        self.body_label.setWordWrap(True)
        self.body_label.setAlignment(Qt.AlignCenter)
        self.body_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        lay.addWidget(self.body_label, stretch=1)

        self.picture = PictureLabel()
        self.picture.setVisible(False)
        lay.addWidget(self.picture, stretch=0)

        self.chart = ScoreChart()
        lay.addWidget(self.chart, stretch=1)

        self.status_label = QLabel("")
        self.status_label.setAlignment(Qt.AlignCenter)
        self.status_label.setWordWrap(True)
        self.status_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.status_label.setStyleSheet("font-size:20px; color:#6b7280;")
        lay.addWidget(self.status_label)

        row = QHBoxLayout()

        self.btn_correct = self.game.make_button(
            "Mark Correct (Y)", lambda: self.handle_override(True)
        )
        self.btn_incorrect = self.game.make_button(
            "Mark Incorrect (N)", lambda: self.handle_override(False)
        )
        self.btn_next = self.game.make_button("Next (Space)", self.handle_space)

        for b in (self.btn_correct, self.btn_incorrect, self.btn_next):
            row.addWidget(b)

        lay.addLayout(row)



    def _init_music(self):

        if QMediaPlayer is None:
            print("Final Jeopardy: QtMultimedia isn't available -- no think music.")
            return

        if not os.path.exists(self.music_path):
            print(
                f"Final Jeopardy: couldn't find {self.music_path} -- "
                f"using {self.fallback_answer_seconds}s with no music."
            )
            return

        self.audio = QAudioOutput(self)
        self.audio.setVolume(1.0)

        self.music = QMediaPlayer(self)
        self.music.setAudioOutput(self.audio)
        self.music.setSource(QUrl.fromLocalFile(self.music_path))



    def _answer_seconds(self):

        # Use the actual length of the song once it has loaded.
        if self.music is not None:

            ms = self.music.duration()

            if ms and ms > 0:
                return int(math.ceil(ms / 1000.0))

        return self.fallback_answer_seconds



    def _play_music(self):

        if self.music is not None:
            self.music.setPosition(0)
            self.music.play()



    def _stop_music(self):

        if self.music is not None:
            self.music.stop()



    # ------------------------------------------------------------------
    # Entry points used by the main window
    # ------------------------------------------------------------------

    def begin(self):

        game = self.game

        self.initial = dict(game.scores)

        if self.require_positive:
            self.eligible = {
                cid: score for cid, score in self.initial.items() if score > 0
            }
        else:
            self.eligible = {
                cid: max(score, 0) for cid, score in self.initial.items()
            }

        game.round_label.setText("Final Jeopardy")
        game.stack.setCurrentWidget(self)

        # Give a logged-in host phone the final clue and its answer.
        self.server.set_admin_state({
            "type": "admin_state",
            "active": True,
            "daily_double": False,
            "category": "FINAL JEOPARDY: " + self.data["category"],
            "value": None,
            "question": self.data["question"] or "(picture clue)",
            "answer": self.data["answer"],
            "status": "Final Jeopardy",
        })

        if not self.eligible:

            QMessageBox.information(
                game,
                "Final Jeopardy",
                "Nobody has a positive score, so no one qualifies for "
                "Final Jeopardy. On to the final scores!",
            )

            self._show_chart()

            return

        self._set_stage("intro")



    def handle_space(self):

        stage = self.stage

        if stage == "intro":
            self._start_wagers()
        elif stage == "closed":
            self._start_reveal()
        elif stage == "reveal_score":
            self._set_stage("reveal_answer")
        elif stage == "reveal_answer":
            self._show_total()
        elif stage == "reveal_total":
            self._next_player()
        elif stage == "chart":
            self._set_stage("winner")



    def handle_override(self, is_correct):

        if self.stage != "reveal_answer":
            return

        cid = self._current()

        self.verdicts[cid] = bool(is_correct)
        self.overridden.add(cid)

        self._render()



    # ------------------------------------------------------------------
    # Wager and answer phases
    # ------------------------------------------------------------------

    def _start_wagers(self):

        self.server.final_begin_wagers(
            self.eligible,
            self.data["category"],
            self.wager_seconds,
        )

        self._set_stage("wagering")

        self._start_countdown(self.wager_seconds)



    def _start_answers(self):

        # Lock in wagers; anyone who didn't wager bets $0.
        self.wagers = {
            cid: int(self.server.final_wagers.get(cid, 0))
            for cid in self.eligible
        }

        seconds = self._answer_seconds()

        self.server.final_begin_answers(self.data["category"], seconds)

        self._set_stage("answering")

        self._play_music()

        self._start_countdown(seconds)



    def _finish_answers(self):

        self._stop_music()

        self.answers = {
            cid: self.server.final_answers.get(cid, "")
            for cid in self.eligible
        }

        self.server.final_close()

        self._set_stage("closed")



    def _phase_done(self):

        if self.stage == "wagering":
            self._start_answers()
        elif self.stage == "answering":
            self._finish_answers()



    def _start_countdown(self, seconds):

        self.deadline = time.monotonic() + seconds
        self.countdown_done = False
        self._cd_color = None

        self.timer.start()

        self._tick()



    def _tick(self):

        remaining = self.deadline - time.monotonic()
        shown = max(0, int(math.ceil(remaining)))

        self.countdown_label.setText(str(shown))

        color = "#dc2626" if shown <= 5 else "#b45309"

        if color != self._cd_color:
            self._cd_color = color
            self.countdown_label.setStyleSheet(
                f"font-size:110px; font-weight:bold; color:{color};"
            )

        total = len(self.eligible)

        if self.stage == "wagering":

            done = sum(1 for cid in self.eligible if cid in self.server.final_wagers)

            self.status_label.setText(f"Wagers in: {done} of {total}")

        elif self.stage == "answering":

            done = sum(1 for cid in self.eligible if self.server.final_answers.get(cid))

            self.status_label.setText(f"Responses in: {done} of {total}")

        if remaining <= 0 and not self.countdown_done:

            self.countdown_done = True

            self.timer.stop()

            self.status_label.setText("Time! Collecting last-second submissions...")

            QTimer.singleShot(GRACE_MS, self._phase_done)



    # ------------------------------------------------------------------
    # Reveal
    # ------------------------------------------------------------------

    def _hide_scoreboard(self):

        self.game.score_bar_container.setVisible(False)
        self.game.round_label.setVisible(False)



    def _start_reveal(self):

        self._hide_scoreboard()

        accepted = [self.data["answer"]] + list(self.data["alternates"])

        for cid in self.eligible:

            ok, sim = grade_answer(
                self.answers.get(cid, ""), accepted, self.match_threshold
            )

            self.verdicts[cid] = ok
            self.similarity[cid] = sim

        # Lowest score first, so the leader goes last.
        self.order = sorted(self.eligible, key=lambda cid: self.initial[cid])

        self.reveal_index = 0

        self._set_stage("reveal_score")



    def _current(self):

        return self.order[self.reveal_index]



    def _show_total(self):

        cid = self._current()

        wager = self.wagers.get(cid, 0)

        delta = wager if self.verdicts.get(cid) else -wager

        self.game.scores[cid] += delta
        self.game.update_score_label(cid)

        self._set_stage("reveal_total")



    def _next_player(self):

        self.reveal_index += 1

        if self.reveal_index < len(self.order):
            self._set_stage("reveal_score")
        else:
            self._show_chart()



    def _show_chart(self):

        self._hide_scoreboard()

        self._set_stage("chart")

        self.chart.set_entries([
            (self.server.player_name(cid), score)
            for cid, score in self.game.scores.items()
        ])



    # ------------------------------------------------------------------
    # Rendering
    # ------------------------------------------------------------------

    def _set_stage(self, stage):

        self.stage = stage

        self._render()



    def resizeEvent(self, event):

        super().resizeEvent(event)

        if self.stage is not None:
            self._render()



    def _scale(self):

        return max(0.6, min(1.8, self.height() / 900.0))



    def _px(self, n):

        return int(n * self._scale())



    def _plain(self, text, max_px=120):

        self.body_label.setTextFormat(Qt.PlainText)

        width = max(self.width() - 160, 400)
        height = max(int(self.height() * 0.45), 200)

        self.body_label.setFont(self.game.fit_font(text, width, height, max_px, 28))
        self.body_label.setText(text)



    def _rich(self, markup):

        self.body_label.setTextFormat(Qt.RichText)
        self.body_label.setFont(self.font())
        self.body_label.setText(markup)



    def _render(self):

        st = self.stage
        category = self.data["category"]

        pic = self.art.present
        show_pic = pic and st in ("answering", "reveal_answer")

        self.countdown_label.setVisible(st in ("wagering", "answering"))
        self.chart.setVisible(st == "chart")

        # A picture-only question has no text to show while answering.
        no_text = st == "answering" and pic and not self.data["question"]

        self.body_label.setVisible(st != "chart" and not no_text)

        self.picture.setVisible(show_pic)

        if show_pic:

            self.art.show_on(self.picture, revealed=(st == "reveal_answer"))

            self.page_layout.setStretchFactor(
                self.body_label, 3 if st == "reveal_answer" else 1
            )
            self.page_layout.setStretchFactor(
                self.picture, 2 if st == "reveal_answer" else 4
            )

        else:

            self.page_layout.setStretchFactor(self.body_label, 1)
        self.btn_correct.setVisible(st == "reveal_answer")
        self.btn_incorrect.setVisible(st == "reveal_answer")
        self.btn_next.setVisible(st in ADVANCE_STAGES)

        if st == "intro":

            n = len(self.eligible)

            self.title_label.setText("FINAL JEOPARDY")
            self._plain(category)
            self.status_label.setText(
                f"{n} player{'s' if n != 1 else ''} qualified  \u2022  "
                f"Space: open wagering"
            )

        elif st == "wagering":

            self.title_label.setText("FINAL JEOPARDY \u2014 PLACE YOUR WAGERS")
            self._plain(category)

        elif st == "answering":

            self.title_label.setText(f"FINAL JEOPARDY \u2014 {category}")
            self._plain(self.data["question"], max_px=(48 if pic else 90))

        elif st == "closed":

            self.title_label.setText("FINAL JEOPARDY")
            self._plain("Time's up!")
            self.status_label.setText("Space: begin the reveal")

        elif st == "reveal_score":

            self.title_label.setText("FINAL JEOPARDY")
            self._rich(self._html_score(self._current()))
            self.status_label.setText("Space: reveal their response")

        elif st == "reveal_answer":

            self.title_label.setText("FINAL JEOPARDY")
            self._rich(self._html_answer(self._current()))
            self.status_label.setText(
                "Y / N: override the grade  \u2022  Space: reveal the total"
            )

        elif st == "reveal_total":

            self.title_label.setText("FINAL JEOPARDY")
            self._rich(self._html_total(self._current()))
            self.status_label.setText("Space: next")

        elif st == "chart":

            self.title_label.setText("FINAL SCORES")
            self.status_label.setText("Space: reveal the winner")

        elif st == "winner":

            self.title_label.setText("FINAL JEOPARDY")
            self._rich(self._html_winner())
            self.status_label.setText("Thanks for playing!")



    def _html_score(self, cid):

        k = self._px

        name = html.escape(self.server.player_name(cid))

        return (
            f'<div style="font-size:{k(100)}px; font-weight:bold; color:#1e3a8a;">{name}</div>'
            f'<div style="font-size:{k(30)}px; color:#6b7280;">going into Final Jeopardy with</div>'
            f'<div style="font-size:{k(130)}px; font-weight:bold;">{money(self.initial[cid])}</div>'
        )



    def _html_answer(self, cid):

        # Shrink the type when a picture shares the screen.
        factor = 0.65 if self.art.present else 1.0

        def k(n):
            return self._px(n * factor)

        name = html.escape(self.server.player_name(cid))
        question = html.escape(self.data["question"])
        correct = html.escape(self.data["answer"])
        category = html.escape(self.data["category"])

        response = html.escape(self.answers.get(cid, "").strip())

        if not response:
            response = "<i>(no response)</i>"

        ok = self.verdicts.get(cid, False)

        if ok:
            verdict = '<span style="color:#16a34a;">\u2714 CORRECT</span>'
        else:
            verdict = '<span style="color:#dc2626;">\u2718 INCORRECT</span>'

        if cid in self.overridden:
            note = "(host override)"
        else:
            note = f"(auto-graded \u2014 {self.similarity.get(cid, 0):.0f}% match)"

        q_px = k(34) if len(self.data["question"]) < 150 else k(26)

        question_html = ""

        if question:
            question_html = f'<div style="font-size:{q_px}px;">{question}</div>'

        return (
            f'<div style="font-size:{k(24)}px; color:#6b7280;">{category}</div>'
            f'{question_html}'
            f'<div style="font-size:{k(22)}px; color:#6b7280;"><br>Correct response</div>'
            f'<div style="font-size:{k(56)}px; font-weight:bold; color:#b45309;">{correct}</div>'
            f'<div style="font-size:{k(22)}px; color:#6b7280;"><br>{name}\'s response</div>'
            f'<div style="font-size:{k(56)}px; font-weight:bold;">{response}</div>'
            f'<div style="font-size:{k(42)}px; font-weight:bold;">{verdict}</div>'
            f'<div style="font-size:{k(18)}px; color:#6b7280;">{note}</div>'
        )



    def _html_total(self, cid):

        k = self._px

        name = html.escape(self.server.player_name(cid))

        wager = self.wagers.get(cid, 0)

        if self.verdicts.get(cid):
            change = f'<span style="color:#16a34a;">+ {money(wager)}</span>'
        else:
            change = f'<span style="color:#dc2626;">\u2212 {money(wager)}</span>'

        final = self.game.scores[cid]

        return (
            f'<div style="font-size:{k(80)}px; font-weight:bold; color:#1e3a8a;">{name}</div>'
            f'<div style="font-size:{k(50)}px; color:#6b7280;">{money(self.initial[cid])}</div>'
            f'<div style="font-size:{k(60)}px; font-weight:bold;">{change}</div>'
            f'<div style="font-size:{k(130)}px; font-weight:bold;">{money(final)}</div>'
        )



    def _html_winner(self):

        k = self._px

        scores = self.game.scores

        if not scores:
            return ""

        top = max(scores.values())

        winners = [
            html.escape(self.server.player_name(cid))
            for cid, score in scores.items()
            if score == top
        ]

        heading = "WINNER" if len(winners) == 1 else "IT'S A TIE!"

        return (
            f'<div style="font-size:{k(50)}px; font-weight:bold; color:#b45309;">{heading}</div>'
            f'<div style="font-size:{k(120)}px; font-weight:bold; color:#1e3a8a;">{" &amp; ".join(winners)}</div>'
            f'<div style="font-size:{k(80)}px; font-weight:bold;">{money(top)}</div>'
        )
