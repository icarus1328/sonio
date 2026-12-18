# Team task board

A small team wants one web page where everybody sees who is doing what. It runs on one computer in the office and
everybody opens it in a browser. There is no sign-in: the team trusts each other.

## User stories

### 1. Add tasks and see them on the board (P1)

A team member opens the board, adds a task with a title and the name of the person who does it, and sees it in the
column "To do". The tasks are still there after the server is restarted.

- Given an empty board, when a member adds the task "Order paint" for "Mia", then the board shows "Order paint" with "Mia" in the column "To do".
- Given a board with tasks, when the server is stopped and started again, then the board shows the same tasks in the same columns.
- Given the form for a new task, when a member sends it without a title, then no task is added and the page says that a title is needed.

### 2. Move a task through the columns (P2)

A team member moves a task from "To do" to "Doing" and from "Doing" to "Done", and back when it was a mistake. Each
column shows how many tasks it holds.

- Given a task in "To do", when a member moves it forward, then it is in "Doing" and no longer in "To do".
- Given a task in "Done", when a member moves it back, then it is in "Doing".
- Given two tasks in "To do" and one in "Done", when the board is shown, then the heading of "To do" shows 2 and the heading of "Done" shows 1.
- Given a task in "Done", when a member deletes it, then it is on the board no longer, also after the page is loaded again.

### 3. Find tasks by person and by text (P3)

A team member with many tasks on the board narrows it down to the tasks of one person, or to tasks whose title
contains a word.

- Given tasks of "Mia" and "Ben", when a member chooses "Mia" as the person, then the board shows only the tasks of "Mia" in all three columns.
- Given the tasks "Order paint" and "Paint the fence" and "Call Ben", when a member searches for "paint", then the board shows the first two and not the third, whatever the capital letters.
- Given a search that finds nothing, when the board is shown, then it says that no task fits and offers to clear the search.

## Edge cases

- A title of more than 200 characters is refused with a message, and nothing is stored.
- A title that contains HTML such as `<b>bold</b>` is shown as that text and not as bold text.

## Functional requirements

- FR-001: The system MUST keep tasks in a store that survives a restart of the server.
- FR-002: The system MUST offer everything the page does also as a JSON interface under /api, so that the team can script it.
- FR-003: The system MUST start with one command that is written in the README.

## Success criteria

- SC-001: A new team member adds, moves and finds a task without being told how.
