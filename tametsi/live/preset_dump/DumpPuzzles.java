import java.io.FileWriter;
import java.io.PrintWriter;
import java.lang.reflect.Field;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;

/**
 * 只读导出 tametsi.exe 归档里 PuzzlePresets 的关卡布局。
 *
 * 用法（仓库根目录）：
 *   javac -cp tametsi.exe -d out DumpPuzzles.java
 *   java -cp "tametsi.exe;out" DumpPuzzles <输出.json>
 *
 * 只调用 puzzle.PuzzlePresets.loadPuzzle(int, Puzzle) 并用反射读公开字段，
 * 不写游戏目录、不启动界面。
 */
public final class DumpPuzzles {
    private static final int MAX_PRESETS = 400;

    public static void main(String[] args) throws Exception {
        String outPath = args.length > 0 ? args[0] : "presets.json";
        // 预设代码会用到若干游戏静态对象（随机源、状态、字体）；先触发它们的静态初始化。
        for (String name : new String[] {
            "util.Util", "game.State", "draw.Theme", "draw.StylePresets", "draw.ColorPresets"
        }) {
            try {
                Class.forName(name);
            } catch (Throwable error) {
                System.err.println("static init " + name + " failed: " + error);
            }
        }
        Class<?> presets = Class.forName("puzzle.PuzzlePresets");
        // 预设代码还会直接使用 game.Game 的静态鼠标处理器与窗口尺寸；补上最小可用的值。
        Class<?> gameClass = Class.forName("game.Game");
        Class<?> mouseClass = Class.forName("io.MouseHandler");
        Object mouse = mouseClass.getConstructor(gameClass).newInstance(new Object[] { null });
        gameClass.getField("mh").set(null, mouse);
        gameClass.getField("w").setInt(null, 1024);
        gameClass.getField("h").setInt(null, 768);
        Object instance = presets.getDeclaredConstructor().newInstance();
        java.lang.reflect.Method load =
                presets.getMethod("loadPuzzle", int.class, Class.forName("puzzle.Puzzle"));
        try (PrintWriter out = new PrintWriter(new FileWriter(outPath), true)) {
            out.print("{\"presets\":[");
            int written = 0;
            int misses = 0;
            for (int index = 0; index <= MAX_PRESETS; index++) {
                Object puzzle;
                try {
                    // Puzzle(int) 会先建好 Graph 与各类列表，再调用 PuzzlePresets.loadPuzzle。
                    puzzle = Class.forName("puzzle.Puzzle")
                            .getDeclaredConstructor(int.class)
                            .newInstance(index);
                } catch (Throwable error) {
                    if (written == 0) {
                        error.printStackTrace();
                    }
                    misses++;
                    if (misses >= 3 || written > 0) {
                        break;
                    }
                    continue;
                }
                Field graphField = puzzle.getClass().getField("G");
                Object graph = graphField.get(puzzle);
                if (graph == null) {
                    misses++;
                    if (misses >= 3 || written > 0) {
                        break;
                    }
                    continue;
                }
                HashMap<?, ?> vertices = (HashMap<?, ?>) graph.getClass().getField("V").get(graph);
                if (vertices == null || vertices.isEmpty()) {
                    misses++;
                    if (misses >= 3 || written > 0) {
                        break;
                    }
                    continue;
                }
                misses = 0;
                if (written > 0) {
                    out.print(",");
                }
                out.print(describe(index, puzzle, graph, vertices));
                written++;
            }
            out.print("],\"count\":" + written + "}");
            out.println();
        }
        System.out.println("presets written: " + outPath);
    }

    private static String describe(int index, Object puzzle, Object graph, HashMap<?, ?> vertices)
            throws Exception {
        StringBuilder json = new StringBuilder();
        json.append("{\"index\":").append(index);
        json.append(",\"id\":").append(quote((String) puzzle.getClass().getField("id").get(puzzle)));
        json.append(",\"title\":").append(quote((String) puzzle.getClass().getField("title").get(puzzle)));
        json.append(",\"text\":").append(quote((String) puzzle.getClass().getField("text").get(puzzle)));
        json.append(",\"cornerFlag\":").append(puzzle.getClass().getField("cornerFlag").getBoolean(puzzle));
        json.append(",\"numMines\":").append(graph.getClass().getField("numMines").getInt(graph));
        json.append(",\"fontFactor\":").append(number(graph.getClass().getField("fontFactor").getDouble(graph)));

        List<Integer> ids = new ArrayList<Integer>();
        for (Object key : vertices.keySet()) {
            ids.add((Integer) key);
        }
        java.util.Collections.sort(ids);

        json.append(",\"nodes\":[");
        boolean first = true;
        for (Integer id : ids) {
            Object node = vertices.get(id);
            Class<?> nodeClass = node.getClass();
            if (!first) {
                json.append(",");
            }
            first = false;
            json.append("{\"id\":").append(nodeClass.getField("id").getInt(node));
            Object pos = nodeClass.getField("pos").get(node);
            if (pos != null) {
                json.append(",\"x\":").append(number(pos.getClass().getField("x").getDouble(pos)));
                json.append(",\"y\":").append(number(pos.getClass().getField("y").getDouble(pos)));
            }
            Object poly = nodeClass.getField("poly").get(node);
            json.append(",\"poly\":");
            appendPoly(json, poly);
            HashSet<?> edges = (HashSet<?>) nodeClass.getField("edges").get(node);
            List<Integer> edgeIds = new ArrayList<Integer>();
            if (edges != null) {
                for (Object edge : edges) {
                    edgeIds.add((Integer) edge);
                }
                java.util.Collections.sort(edgeIds);
            }
            json.append(",\"edges\":").append(edgeIds.toString());
            json.append(",\"text\":").append(quote((String) nodeClass.getField("text").get(node)));
            json.append(",\"smallTile\":").append(nodeClass.getField("smallTile").getBoolean(node));
            json.append(",\"colorFactor\":")
                    .append(number(nodeClass.getField("colorFactor").getDouble(node)));
            Object textSize = nodeClass.getField("textSize").get(node);
            json.append(",\"textSize\":").append(textSize == null ? "null" : number((Double) textSize));
            json.append(",\"hasMine\":").append(nodeClass.getField("hasMine").getBoolean(node));
            json.append("}");
        }
        json.append("]");

        json.append(",\"hints\":[");
        java.util.ArrayList<?> hints = (java.util.ArrayList<?>) puzzle.getClass().getField("hints").get(puzzle);
        if (hints != null) {
            first = true;
            for (Object hint : hints) {
                Class<?> hintClass = hint.getClass();
                if (!first) {
                    json.append(",");
                }
                first = false;
                HashSet<?> hintIds = (HashSet<?>) hintClass.getField("ids").get(hint);
                json.append("{\"ids\":").append(hintIds.toString());
                json.append(",\"numMines\":").append(hintClass.getField("numMines").getInt(hint));
                json.append(",\"hintColor\":").append(hintClass.getField("hintColor").getInt(hint));
                Field dark = hintClass.getDeclaredField("isDark");
                dark.setAccessible(true);
                json.append(",\"isDark\":").append(dark.getBoolean(hint));
                java.awt.Color color = (java.awt.Color) hintClass.getField("defaultColor").get(hint);
                json.append(",\"color\":").append(color == null ? "null" : "[" + color.getRed() + ","
                        + color.getGreen() + "," + color.getBlue() + "]");
                json.append("}");
            }
        }
        json.append("]");

        json.append(",\"columnHints\":[");
        java.util.ArrayList<?> columns =
                (java.util.ArrayList<?>) puzzle.getClass().getField("columnHints").get(puzzle);
        if (columns != null) {
            first = true;
            for (Object column : columns) {
                Class<?> columnClass = column.getClass();
                if (!first) {
                    json.append(",");
                }
                first = false;
                HashSet<?> columnIds = (HashSet<?>) columnClass.getField("ids").get(column);
                json.append("{\"ids\":").append(columnIds.toString());
                json.append(",\"numMines\":").append(columnClass.getField("numMines").getInt(column));
                Object textLocation = columnClass.getField("textLocation").get(column);
                json.append(",\"x\":").append(textLocation == null ? "null"
                        : number(textLocation.getClass().getField("x").getDouble(textLocation)));
                json.append(",\"y\":").append(textLocation == null ? "null"
                        : number(textLocation.getClass().getField("y").getDouble(textLocation)));
                json.append(",\"rotation\":")
                        .append(number(columnClass.getField("textRotation").getDouble(column)));
                json.append(",\"sizeFactor\":")
                        .append(number(columnClass.getField("textSizeFactor").getDouble(column)));
                json.append(",\"bent\":").append(columnClass.getField("bent").getBoolean(column));
                json.append("}");
            }
        }
        json.append("]");
        json.append("}");
        return json.toString();
    }

    private static void appendPoly(StringBuilder json, Object poly) throws Exception {
        if (poly == null) {
            json.append("null");
            return;
        }
        java.util.ArrayList<?> points =
                (java.util.ArrayList<?>) poly.getClass().getField("points").get(poly);
        json.append("[");
        boolean first = true;
        for (Object point : points) {
            if (!first) {
                json.append(",");
            }
            first = false;
            json.append("[")
                    .append(number(point.getClass().getField("x").getDouble(point)))
                    .append(",")
                    .append(number(point.getClass().getField("y").getDouble(point)))
                    .append("]");
        }
        json.append("]");
    }

    private static String number(double value) {
        if (Double.isNaN(value) || Double.isInfinite(value)) {
            return "null";
        }
        return String.format(java.util.Locale.ROOT, "%.6f", value);
    }

    private static String quote(String value) {
        if (value == null) {
            return "null";
        }
        StringBuilder out = new StringBuilder("\"");
        for (int i = 0; i < value.length(); i++) {
            char ch = value.charAt(i);
            switch (ch) {
                case '"':
                    out.append("\\\"");
                    break;
                case '\\':
                    out.append("\\\\");
                    break;
                case '\n':
                    out.append("\\n");
                    break;
                case '\r':
                    out.append("\\r");
                    break;
                case '\t':
                    out.append("\\t");
                    break;
                default:
                    if (ch < 0x20) {
                        out.append(String.format("\\u%04x", (int) ch));
                    } else {
                        out.append(ch);
                    }
            }
        }
        return out.append("\"").toString();
    }
}
