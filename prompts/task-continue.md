# Carry on
A Claude usage limit stopped you in the middle of this task. It has reset, and this is the same session: everything
above still applies, including the rules for the result file.

What is still there: `/work`, exactly as you left it, with your commits and your uncommitted changes{{branch_note}}.

What is gone, because this is a new container:
- background processes, such as dev servers and databases
- packages you installed outside `/work`
- `/tmp`, your home folder and `/out`
- saved copies of long tool output

Start with `git status` if `/work` is a git repository, and check what the last command you ran did: it may have been
cut off. Then finish the task and write `/out/result.json`.
