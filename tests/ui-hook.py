"""Test only: gives TV mode's shell.qml a "uitest" IPC target (pictures, a compile check of
every page, playing a file).   ui-hook.py APP_DIR"""
import re, sys

p = sys.argv[1] + "/shell.qml"
s = open(p).read()
m = re.search(r"\n(\s*)TvRoot \{\n(\s*id: (\w+))?", s)
root = m.group(3) or "uiTestRoot"
if not m.group(3):
    s = s[:m.end()] + m.group(1) + "    id: uiTestRoot\n" + s[m.end():]
i = s.rstrip().rindex("}")
open(p, "w").write(s[:i] + '''
    IpcHandler {
        target: "uitest"

        function grab(path: string): string {
            return ROOT.grabToImage(r => console.info("[uitest] saved " + path + " " + r.saveToFile(path))) ? "ok" : "no";
        }

        function compile(files: string): string {
            const bad = [];
            const list = files.split(",");
            for (const f of list) {
                const c = Qt.createComponent(Qt.resolvedUrl(f));
                if (c.status !== Component.Ready) {
                    console.error("[uitest] BROKEN " + f + ": " + c.errorString());
                    bad.push(f);
                }
            }
            return bad.length ? "BROKEN " + bad.join(" ") : list.length + " files fine";
        }

        function play(path: string): string {
            Player.play({ items: [{ id: "uitest", title: "Test video", source: path }], index: 0 });
            return "asked";
        }
    }
}
'''.replace("ROOT", root))
