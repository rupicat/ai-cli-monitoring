# Create a desktop pet

Open **Options → Display → Display mode → Pet mode**. The three rows beside
the pet show Claude, GPT, and Antigravity. Click the pet for a compact usage
summary. The status rows beside the pet reappear when you close the summary.
Select a service row to show its sessions. Expanding Antigravity also shows its Claude / GPT shared quota. Drag the pet to move it, or right-click it to open Options.
Its position is saved separately from the existing window.

Under **Pet management**, use **Character size** to scale the pet from 50% to 200%.
Choose **Show 5-hour quota** and **Show weekly quota** to control which bars appear.
Both bars show the time until reset and the remaining percentage. With one period enabled, its bar uses the full row.
Choose **Export pet** as a starting point.
Edit the images or manifest, ZIP the files at the archive root, and choose
**Import pet**. Preview it there and choose **Apply and save**. Use **Use default**
to select the bundled Office Pet with an animation for each of the four states.

Place a UTF-8 file named exactly pet.json at the root. The format is:

    {
      "version": 1,
      "name": "My pet",
      "images": {
        "idle": "idle.png",
        "working": "typing.webp",
        "attention": "waiting.png",
        "completed": "done.png"
      }
    }

Only idle is required. A state without artwork uses idle. You may assign
one image to more than one state. Keep images aligned on the same transparent
canvas. Use PNG or WebP, with a maximum of 512 pixels on each side, no more
than 120 frames per animation and at most 16 million decoded pixels per
image. Keep both the ZIP and its uncompressed contents under 8 MiB. File
names may contain ASCII letters, digits, underscores and hyphens. The ZIP
contains only the manifest and referenced images. Turn off **Animate pet**
to show the first frame of each animation.

Imported ZIPs are copied into the monitor's data/pets folder when applied.
The app selects the saved copy so you can move the original ZIP elsewhere.
