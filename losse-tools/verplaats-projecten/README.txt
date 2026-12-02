COPYING PROJECT FOLDERS TO A NETWORK SHARE AND CLEANING UP AFTERWARDS
(Nederlandse versie: LEESMIJ.txt)

This tool is separate from the anonymisation export itself. It consists of
TWO separate scripts that run under TWO DIFFERENT ACCOUNTS, because the
account with access to the network share only has copy permissions there
(no delete permissions):

STEP 1 - COPY (account with copy-only permissions on the share)
  KOPIEER-PROJECTEN-NAAR-SHARE.ps1   the script itself
  START-KOPIEREN.bat                 starts it visibly (testing/troubleshooting)
  START-KOPIEREN-VERBORGEN.vbs       starts it invisibly in the background

  Copies finished batch project folders from the local source folder (the
  folder in which dicom_export creates batch projects, set via
  batch_output_path) to the network share. After a successful copy it places a
  small flag file (overgezet.flag) in the LOCAL project folder - not on the
  share.

STEP 2 - CLEAN UP (another account, which DOES have local delete permissions)
  VERWIJDER-GEKOPIEERDE-PROJECTEN.ps1   the script itself
  START-OPRUIMEN.bat                    starts it visibly (testing/troubleshooting)
  START-OPRUIMEN-VERBORGEN.vbs          starts it invisibly in the background

  Periodically checks the same source folder for project folders containing
  that flag file, and only then removes them. This way a project folder is
  never removed before it is safely on the share.

Together these two scripts make sure the source folder empties over time,
even though neither account can do this (copy + delete) on its own.

Both scripts run continuously in the background (a loop with an interval,
every 15 minutes by default) until the process is terminated, for example
on sign-out, restart or via Task Manager. So they are not tasks that run
once and stop.

A project folder is only copied once it contains the file
project_rapport.csv. That file only appears when the whole batch export of
that project has finished (see dicom_export/jobs.py:
write_project_overview in the main application). Project folders without
that file are still in progress and are skipped.

Example of the folder structure after the copy step, before cleanup:
  sourcefolder\
    project1\
      project_rapport.csv
      <patient folder>\...
      overgezet.flag          <- set by step 1, after a successful copy
    project2\
      project_rapport.csv     <- no overgezet.flag yet: not copied yet
      <patient folder>\...

If a folder with the same project name already exists on the network share,
a timestamp is appended to the name so that nothing is overwritten.

CONFIGURATION
Open KOPIEER-PROJECTEN-NAAR-SHARE.ps1 and fill in the parameters at the top
(replace the placeholders VUL-HIER-DE-BRONMAP-IN and VUL-HIER-DE-NETWERKSHARE-IN,
Dutch for "fill in the source folder / network share here"):
  $SourceFolder      = the local source folder (batch_output_path)
  $DestinationFolder = the full network share path, e.g. \\server\share\DICOM-Anon-Exports
  $IntervalMinutes   = how often (in minutes) to check for newly
                       finished projects; default 15.

Open VERWIJDER-GEKOPIEERDE-PROJECTEN.ps1 and fill in the same $SourceFolder
at the top as in KOPIEER-PROJECTEN-NAAR-SHARE.ps1 (and optionally its own
$IntervalMinutes).

USAGE (for each of the two scripts, see the table above)
- With a visible window (useful for testing/troubleshooting): start the
  corresponding START-*.bat file. The window stays open and shows every
  round, instead of disappearing immediately.
- Invisibly in the background (recommended for daily use): start the
  corresponding START-*-VERBORGEN.vbs file. No window appears; the process
  keeps running until sign-out/restart or until you stop it manually via
  Task Manager (look for "powershell.exe" or the script name).
- Automatically at start-up without Task Scheduler access: place a shortcut
  to the relevant -VERBORGEN.vbs file in the startup folder of the account
  used: %APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup. Note: this
  only starts once that account signs in interactively, not before sign-in
  when Windows itself starts. Do this for BOTH scripts, each under its own
  account.
- With Task Scheduler access (via the infrastructure/server team): register
  both scripts separately, each under its own account, with the trigger
  "At startup".

Log files are in the logs folder: one file for each time a process was
started, containing one line per copy/delete action or error while it is
running.
