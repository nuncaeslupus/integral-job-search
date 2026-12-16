# The README demo: `make demo` renders this to demo/demo.gif.
# Two invented candidates are seeded into a throwaway $INTEGRAL_HOME (demo/seed.py).
Output demo/demo.gif
Require python
Set Shell bash
Set FontSize 13
Set Width 1400
Set Height 560
Set Padding 20
Set Theme "Catppuccin Mocha"
Set TypingSpeed 25ms

Hide
Type "export PS1='$ ' INTEGRAL_HOME=$(mktemp -d) && python demo/seed.py $INTEGRAL_HOME/profiles && clear"
Enter
Sleep 2s
Show

Type "# Step 0: who is this? Two invented profiles exist, so it asks."
Enter
Type "python -m integral.step0_open open"
Sleep 400ms
Enter
Sleep 2500ms

Type "# A name is never enough on its own: it asks for a yes."
Enter
Type "python -m integral.step0_open open --name 'Alex Demo'"
Sleep 400ms
Enter
Sleep 2500ms

Type "# Confirmed: it resumes where Alex left off and offers the next steps."
Enter
Type "python -m integral.step0_open open --name 'Alex Demo' --confirmed"
Sleep 400ms
Enter
Sleep 3s

Type "# An unknown name opens nobody's profile, it offers to create one."
Enter
Type "python -m integral.step0_open open --name 'Nova Nobody'"
Sleep 400ms
Enter
Sleep 3s
