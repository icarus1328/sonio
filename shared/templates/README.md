# Example requests

Text to paste into **What should be built?** Good requests name the functions or commands, give examples, and say what happens with bad input.

## Text statistics (small, good first try)

> Build a small Python module that analyses text. It provides a function that returns the number of words, the number of unique words ignoring case, and the three most common words with their counts. Empty text returns zeros and an empty list. A value that is not a string raises TypeError.

## Task store with SQLite (medium)

> Build a Python module that stores tasks in a SQLite file. A task has an id, a title, a done flag and a creation time. Provide functions to add, list, complete and delete tasks. An empty title raises ValueError. Completing or deleting an unknown id raises KeyError. Tasks are still there after the file is opened again.

## Change in an existing repository

> Inventory.remove currently lets stock go below zero. Change it so that removing more than is in stock raises ValueError and leaves the stock unchanged, and removing zero or a negative quantity raises ValueError. Existing behaviour must keep working.
