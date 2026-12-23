- **`include config.mk` then `CFLAGS += -Wall`:** an included makefile is read where it is included, so a later
  `+=` appends to what it sets and a later `=` replaces it, as make does; includes in a conditional count where it
  holds ([#816](https://github.com/found-empty/emptyproof/issues/816)).
