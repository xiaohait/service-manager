"""端到端探测：Dbusmenu.Server + 手写 SNI item → 注册到 StatusNotifierWatcher"""
import os, time
import gi
gi.require_version("Gio", "2.0")
gi.require_version("Dbusmenu", "0.4")
from gi.repository import Gio, GLib, Dbusmenu

SNI_XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <method name="ContextMenu"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="Activate"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="SecondaryActivate"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="Scroll"><arg name="delta" type="i" direction="in"/><arg name="orientation" type="s" direction="in"/></method>
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
  </interface>
</node>
"""

def main():
    conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    pid = os.getpid()
    item_name = f"org.kde.StatusNotifierItem-{pid}-99"
    item_path = "/StatusNotifierItem"
    menu_path = "/StatusNotifierItem/Menu"

    server = Dbusmenu.Server.new(menu_path)
    root = Dbusmenu.Menuitem.new()
    hdr = Dbusmenu.Menuitem.new()
    hdr.property_set("label", "SNI 探测")
    hdr.property_set_bool("enabled", False)
    root.child_append(hdr)
    sep = Dbusmenu.Menuitem.new()
    sep.property_set("type", "separator")
    root.child_append(sep)
    it = Dbusmenu.Menuitem.new()
    it.property_set("label", "探测项（点我）")
    it.property_set("type", "standard")
    it.connect("item-activated", lambda *a: print(">>> item-activated", a, flush=True))
    it.connect("event", lambda *a: print(">>> event", a, flush=True))
    root.child_append(it)
    server.set_root(root)
    print("dbusmenu tree OK at", menu_path, flush=True)

    props = {
        "Category": GLib.Variant("s", "ApplicationStatus"),
        "Id": GLib.Variant("s", "svc-mgr-probe"),
        "Title": GLib.Variant("s", "服务管理器探测"),
        "Status": GLib.Variant("s", "Active"),
        "IconName": GLib.Variant("s", "computer-symbolic"),
        "ItemIsMenu": GLib.Variant("b", True),
        "Menu": GLib.Variant("o", menu_path),
    }
    node = Gio.DBusNodeInfo.new_for_xml(SNI_XML)
    iface = node.interfaces[0]

    def on_method(conn_, sender, bus_type, message, invocation, user_data):
        print(f">>> SNI method {message.get_method_name()}", flush=True)
        invocation.return_value(None)
        return True  # 已处理，避免 GLib 自动错误回复

    state = {"logged": False}
    def on_prop(*args):
        if not state["logged"]:
            print("on_prop args shape:", [type(a).__name__ for a in args], args[:3], flush=True)
            state["logged"] = True
        # 形状未知时按末两位 (iface, prop) 尝试
        prop_name = args[-1] if isinstance(args[-1], str) else None
        return props.get(prop_name)

    rep = conn.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus",
                         "org.freedesktop.DBus", "RequestName",
                         GLib.Variant("(su)", (item_name, 0)),
                         GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, 5000, None)
    print("RequestName reply:", rep.unpack(), flush=True)
    conn.register_object(item_path, iface, on_method, on_prop)
    print("owning", item_name, flush=True)

    watcher = "org.kde.StatusNotifierWatcher"
    wpath = "/StatusNotifierWatcher"
    conn.call_sync(watcher, wpath, "org.kde.StatusNotifierWatcher",
                   "RegisterStatusNotifierItem",
                   GLib.Variant("(s)", (item_name,)),
                   GLib.VariantType("()"), Gio.DBusCallFlags.NONE, 5000, None)
    print("RegisterStatusNotifierItem OK", flush=True)

    conn.signal_subscribe(watcher, "org.kde.StatusNotifierWatcher",
                          "StatusNotifierItemRegistered", wpath, None,
                          Gio.DBusSignalFlags.NONE,
                          lambda *a: print(">>> Registered signal:", a, flush=True))

    ctx = GLib.MainContext.default()
    t0 = time.monotonic()
    while time.monotonic() - t0 < 4.0:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.05)
    print("PROBE DONE", flush=True)

if __name__ == "__main__":
    main()
