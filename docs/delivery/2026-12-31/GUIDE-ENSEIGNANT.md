# CIRRUS

**Teacher guide · Group 5 · December 31, 2026**

## Follow a demonstration session

This guide follows a fictional session with six students. The interface is in English. The names of the buttons are **in bold**.

- **Without installing anything**: open **UI/index.html** in a browser. This gallery shows each step in pictures. It does not contact the cloud.
- **To use the application yourself**: the group starts the interactive demonstration on its own computer. It is not in the archive.

**Good to know.** The students are fictional and the responses are scripted. The real recognition does not identify the students yet. The label **Synthetic demo** must be visible at the top of each page. Never use a real photo of a student.

## 1. Sign in

In **Teacher identity**, choose **Synthetic teacher**, then click **Sign in**. This choice simulates the sign-in. In the version planned for the cloud, Keystone checks the identity and the rights.

## 2. Choose the module and the session

1. Choose the module offered in **Module**.
2. To see the roster of the module, click **View current official roster**, then go back with **Back to modules**.
3. Click **Load sessions** and choose the session in **Attendance session**.
4. Click **Open official roster**.

## 3. Check the official roster

Check the six students and their order before you continue. The final sheet will follow exactly this order. If the session or the roster is wrong, click **Back to modules**.

[Capture guide-liste : Official roster of the fictional session]

## 4. Send a photo

1. Click **Choose a classroom photo**.
2. First choose the invalid demonstration file: an error message must appear.
3. Then choose the synthetic image provided by the group. The format must be PNG or JPEG, with a maximum size of 10 MiB.
4. Click **Upload photo**.

[Capture guide-photo : Synthetic image ready to be sent]

The button **Continue to sample** opens another path, with examples that are already prepared.

## 5. Wait for the result

The screen shows **Processing**, then **Completed. The result is ready for human review.** Then click **Open human review**. If it fails, stop and read the message.

## 6. Check each face and each student

[Capture guide-revue : Review screen before the decisions]

**The faces, in Detection flags.** Assign each face to a student or choose **Exclude detection**, with a reason. In the example:

| Face | Decision in the scenario |
|---|---|
| face-known | SYN-001 |
| face-duplicate | SYN-001: same student, only one row |
| face-unknown | SYN-002, identity checked by hand |
| face-ambiguous | SYN-005, and not SYN-004 |

**The students, in Individual attendance decisions.** Choose **Present** or **Absent** for each one and write a reason. Each absence also needs a confirmation box. A face that is missing from the photo does not prove an absence: in the example, SYN-003 is not detected, but a roll call confirms that this student is present.

To finish, fill in **Session review reason** and click **Review final decisions**. If a field is missing, the application shows **Complete the review** and blocks the next step.

## 7. Finalize and download the CSV

1. Compare the total and the order with the table below. To correct something, click **Back to review**.
2. If everything is right, click **Finalize attendance**, write a reason in **Finalization reason**, then click **Confirm finalization**. The sheet can no longer be changed.
3. Click **Download finalized attendance CSV**.
4. Check the file: one row per student, in the official order, with P or A.
5. Click **Sign out**. **Reset demo** resets the demonstration.

[Capture guide-finalisation : Confirmation of the finalization]

| Official order | 1 | 2 | 3 | 4 | 5 | 6 |
|---|---|---|---|---|---|---|
| Fictional student | SYN-003 | SYN-001 | SYN-006 | SYN-002 | SYN-005 | SYN-004 |
| Decision | P | P | A | P | P | A |

Expected total: four present and two absent. A detection never marks a student absent automatically.

## If there is a problem

| Message | What to do |
|---|---|
| File refused | Choose a PNG or JPEG file of 10 MiB at most. |
| **No modules are assigned to this synthetic identity** | Click **Sign out** and choose **Synthetic teacher**. |
| **Recognition is still pending** | Click **Retry**. |
| **Recognition failed** or **Recognition is incomplete** | The review and the export stay blocked. Click **Choose another photo**. |
| **Complete the review** | Follow the links in the message, fill in the reasons and confirm each absence. |
| **Open current review** is offered | The review has changed. Load the latest version again, then recheck all the decisions. |

Closing or refreshing the page erases the current exercise. A CSV that is already downloaded stays on the computer.
