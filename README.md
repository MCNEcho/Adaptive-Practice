# Adaptive Practice

A desktop practice-test app that adapts to what you know. Import a question file, answer questions in short rounds, and each question retires once you get it right 3 times in a row. Retired questions come back later for spaced review, and you can take timed practice exams scored by competency.

It's a single Python file that uses only the standard library, so there's nothing to install beyond Python itself. It runs on Windows, macOS, and Linux.

## Features

- **Adaptive rounds:** the questions you know least come up first, and the answer choices are reshuffled every time.
- **Profiles:** each question file gets its own profile. A profile shows a progress bar of retired questions, how many are still in rotation, rounds played, and accuracy.
- **Practice exams:** you choose the length, time limit, clock style, timeout and pause rules, question mix, and a target score. Results are broken down by competency and topic.
- **Spaced review:** retired questions come back for checks on a schedule you choose, so you don't forget them.
- **Answer styles:** multiple choice, think-first (choices hidden until you reveal them), self-graded recall, or a mix.
- **Study tools:** focused rounds on one topic, a searchable question browser, undo, and a round-history chart.
- **Comfort:** six color themes, including high-contrast and colorblind-friendly ones, plus zoom from 80% to 200% and full keyboard control.
- **Safe saving:** progress saves after every answer, the app keeps a backup copy automatically, and you can back up and restore all your data.

## Requirements

- Python 3.7 or newer, with Tkinter (included in the standard installers from python.org).

| System | Notes |
| --- | --- |
| Windows | Install Python 3 from [python.org](https://www.python.org/downloads/). |
| macOS | Install Python 3 from [python.org](https://www.python.org/downloads/) rather than using the Python that comes with Apple's developer tools, which ships an older window toolkit. |
| Linux | Python 3 is usually installed already. If the app says Tkinter is missing, install it (Ubuntu/Debian: `sudo apt install python3-tk`). |

## Running the app

| System | How |
| --- | --- |
| Windows | Double-click `PracticeApp.pyw`. If it doesn't open, right-click it, choose **Open with**, and pick Python. |
| macOS | In Terminal: `python3 PracticeApp.pyw` |
| Linux | `python3 PracticeApp.pyw` |

## Getting started

1. Click **Import question file…** (or **File > Import Question File**, Ctrl+O / Cmd+O).
2. Choose a question file (see [Question file format](#question-file-format)). You can rename the profile while importing. If you select several files, each one becomes its own profile.
3. Open the profile and start a round.

## How rounds work

- Each round serves 10 questions by default. You can change this to 5–25 in Settings.
- Answer a question correctly 3 times in a row and it retires from regular rounds.
- A wrong answer resets that question's streak to zero, however high it was.
- Each round picks the lowest-streak questions first.
- When fewer questions are left than a full round, the round serves whatever remains.
- If you close the app mid-round, you can resume where you left off.

## Answer styles

You can set the answer style in **Settings > Practice**, under **View > Answer Style**, or from the menu on a profile. Styles apply to practice rounds and spaced reviews. Practice exams always use multiple choice.

| Style | How it works |
| --- | --- |
| Multiple choice | Pick from the choices. |
| Think first, then choose | The choices stay hidden until you reveal them (Space or Enter). Then you pick one, and it's graded automatically. |
| Self-graded recall | Answer in your head, reveal the answer and explanation, then press **Y** (I got it) or **N** (I missed it). This counts toward your streak like any other answer. Pressing Enter won't grade it for you by accident. |
| Mixed | Each question is randomly multiple choice or self-graded recall. |

Undo works in every style.

## Spaced review

Retired questions come back for quick checks so they stay fresh. The **Spaced review** card on each profile shows how many checks are due and when the next one is. Regular rounds never include retired questions. You can change these options in **Settings > Review**.

| Option | Choices |
| --- | --- |
| Schedule | Off · Intensive (checks after 1, 3, 7 days) · **Standard** (3, 7, 14, 30 days) · Relaxed (7, 14, 30, 60 days) |
| When I miss a check | **Send it back into practice** (its streak resets to 0) · Keep it retired (its schedule starts over) |
| After the last check | **Keep checking it at the longest gap** · Stop reviewing it (it counts as mastered) |
| Questions per review round | 5 · **10** · 15 · 20 · 25 · every question that's due |

Defaults are in bold. **Review retired now** checks any retired question, least recently checked first, even when none are due and even with the schedule turned off.

## Practice exams

You can start one from the **Practice exam** card on a profile, or from **View > Practice Exam**. You won't see whether you're right until you submit. During the exam you can move between questions, change answers, and flag questions to come back to. The setup screen remembers your last choices.

| Option | Choices |
| --- | --- |
| Length | 10, 25, 50, 75, all, or a custom number of questions |
| Time limit | None, 15, 30, 45, 60, 90, 120, or 180 minutes, or a custom limit up to 600 minutes. The setup screen shows the pace per question. |
| Clock | Show time remaining, show time used, or hide the clock. With a time limit, you get warnings at 10, 5, and 1 minute left, even with the clock hidden. |
| When time runs out | Submit automatically, or let you finish (the overtime is noted on your results) |
| Pausing | Allow pausing (the clock stops while paused or when you exit), or Strict (no pausing, and the clock keeps running even if you exit or close the app) |
| Which questions | Match the competency weights in the question file, or a random mix spread across topics. You can optionally leave out retired questions. |
| Target score | Your own goal, shown on your results |
| After the exam | Optionally send the questions you miss back into practice. Otherwise exam answers don't change your streaks or accuracy. |

During the exam, a numbered grid shows which questions are answered, blank, or flagged; click a number to jump to that question. **Review and submit** lists anything still blank before you hand the exam in.

Results show:
- your score, your target, and your time
- a score for each competency and topic
- every question with your answer, the correct answer, and the explanation, filtered by Missed, Flagged, or All

**Practice the questions I missed** starts a focused round of just those questions. Your last 5 exams are listed on the profile, and the app keeps the last 50.

## Other study tools

- **Focus areas:** each profile lists your three lowest-accuracy topics, each with a **Practice** button. You can also select any topic in **Performance by topic** and practice just that topic.
- **Browse questions** (Ctrl+F / Cmd+F): search every question and filter by topic or status (New, Missed last time, Streak 1, Streak 2, Retired, Review due). Turn off **Show answers** to quiz yourself.
- **Undo** (Ctrl+Z / Cmd+Z): puts a question back exactly as it was, as long as you haven't moved on to the next question.
- **Round history:** a chart of your last 30 rounds (reviews in gray), with your average, best, total study time, and how many days in a row you've studied.

## Settings

You can open Settings from **File > Settings** (Ctrl+, / Cmd+,). It has three tabs: Appearance, Practice, and Review.

- **Color themes:** Light, Dark, Sepia, Ocean, High contrast, and Colorblind-friendly (blue for correct, orange for wrong). Every theme meets WCAG AA text contrast.
- **Text size:** 80% to 200%.
- **Auto-advance:** after a correct answer, move to the next question automatically. Wrong answers always wait, so you can read the explanation.

The app remembers your theme, text size, round size, answer style, review options, last exam options, and window size and position.

## Keyboard shortcuts

On a Mac, use Cmd instead of Ctrl. Press F1 in the app for the full list.

| Rounds and reviews | |
| --- | --- |
| `1`–`4` or `A`–`D` | Answer |
| `Space` / `Enter` | Show the choices or the answer (think-first and recall) |
| `Y` / `N` | I got it / I missed it (self-graded recall) |
| `Enter` | Next question |
| `Ctrl+Z` | Undo answer |
| `Esc` | Save and exit |

| Practice exams | |
| --- | --- |
| `1`–`4` or `A`–`D` | Choose an answer (you can change it) |
| `←` / `→` | Previous / next question |
| `F` | Flag or unflag the question |
| `Esc` | Save and exit (on the review screen: back to the exam; when paused: resume) |

| Anywhere | |
| --- | --- |
| `Ctrl` `+` / `Ctrl` `−` / `Ctrl` `0` | Zoom in / zoom out / actual size (`Ctrl` + mouse wheel also zooms) |
| `Ctrl+F` | Browse questions (from a profile) |
| `Ctrl+O` | Import a question file |
| `Ctrl+,` | Settings |
| `Tab` / `Shift+Tab` | Move between answers and buttons |
| `Esc` | Go back one screen |
| `F1` | Keyboard shortcuts |
| `Ctrl+Q` | Quit |

## Profile options

The **More** button on each profile offers:

- **Rename** the profile.
- **Update questions from file:** load a revised version of the question file. Progress is kept for questions whose `id` didn't change, and new questions start fresh.
- **Reset progress:** clears streaks, accuracy, round and practice exam history, the review schedule, and rounds played.
- **Delete profile:** removes the profile and its progress. Your original question file isn't touched.

## Where your progress is saved

| System | Location |
| --- | --- |
| Windows | `%APPDATA%\AdaptivePractice\profiles.json` |
| macOS | `~/Library/Application Support/AdaptivePractice/profiles.json` |
| Linux | `~/.local/share/AdaptivePractice/profiles.json` (or under `$XDG_DATA_HOME` if set) |

**File > Open Data Folder** takes you there. The app keeps a backup copy (`profiles.json.bak`) and restores it automatically if the main file is ever damaged.

**File > Back Up All Data** saves every profile and its progress, including practice exams and review schedules, to one file. **File > Restore From Backup** loads it back, on the same computer or another one. Before restoring, your current data is copied aside in the data folder.

## Question file format

A question file is JSON:

```json
{
  "meta": {
    "name": "My Course Practice",
    "competencies": [
      { "name": "Crafts Effective Prompts", "weight": 24, "topics": ["Key Components"] }
    ]
  },
  "questions": [
    {
      "id": "Q001",
      "topic": "Key Components",
      "competency": "Crafts Effective Prompts",
      "stem": "Which prompt component assigns the AI a role?",
      "options": ["Persona", "Context", "Instructions", "Tone"],
      "answer": 0,
      "explanation": "Assigning a role is the persona component."
    }
  ]
}
```

| Field | Required | Description |
| --- | --- | --- |
| `stem` | Yes | The question text. |
| `options` | Yes | 2 to 6 answer choices, with no duplicates. |
| `answer` | Yes | The correct option's position counting from 0 (0 = first option), or its exact text. |
| `id` | No | A stable ID. Keeps your progress when you update the file. |
| `topic` | No | Groups questions in the topic table and focused rounds. |
| `competency` | No | Groups topics in the breakdown table. |
| `explanation` | No | Shown after you answer. |
| `meta.name` | No | Suggested profile name. |
| `meta.competencies` | No | A list of `{"name", "weight", "topics"}`. It sets the order of the topic table, and the weights let a practice exam give each competency its share of questions. Without weights, exams use a random mix spread across topics. |

A plain list of question objects (without `meta`) also works. If a file has problems, the app lists each one by question number and doesn't import the file, so a mistake can't slip in silently.
