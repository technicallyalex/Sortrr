import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import "."

Dialog {
    id: panel
    objectName: "connectionsDialog"
    title: "Connections"
    anchors.centerIn: parent
    width: Math.min(940, parent.width - 40)
    height: Math.min(740, parent.height - 40)
    modal: true
    padding: 20
    property var services: controller.connections
    property string current: "qBittorrent"
    property var saved: services[current] || ({})
    property bool busy: controller.state.busy || controller.watchInfo.busy
    property bool torrent: current === "qBittorrent"
    readonly property bool ssh: address.text.startsWith("ssh://")
    property bool manager: current === "Sonarr" || current === "Radarr"
    property bool server: !manager && !torrent && current !== "Seerr"
    property bool checking: false
    property bool mapping: manager || torrent || (server && (local.text !== "" || remote.text !== ""))
    property var defaults: ({
        "qBittorrent": ["8080", "/downloads"], "Sonarr": ["8989", "/media/tv"],
        "Radarr": ["7878", "/media/movies"], "Jellyfin": ["8096", ""],
        "Plex": ["32400", ""], "Emby": ["8096", ""], "Seerr": ["5055", ""]
    })

    function edit(name) {
        current = name
        checking = false
        const row = services[name] || {}
        address.text = row.url || ""
        username.text = row.username || ""
        secret.clear()
        local.text = row.local || ""
        remote.text = row.remote || defaults[name][1]
    }
    onAboutToShow: {
        edit(current)
        checking = !!controller.connectionMessage
        controller.refresh_downloads()
    }
    onClosed: secret.clear()
    Connections {
        target: controller
        function onServiceConnected(name) { if (name === panel.current) secret.clear() }
    }
    background: Rectangle { color: Theme.surface; radius: 14; border.color: Theme.line }
    header: RowLayout {
        implicitHeight: 64
        height: implicitHeight
        spacing: 8
        Label {
            text: panel.title; font.pixelSize: 21; font.weight: Font.DemiBold
            color: Theme.ink; Layout.leftMargin: 20; Layout.fillWidth: true
            Layout.alignment: Qt.AlignVCenter
        }
        ActionButton {
            Layout.alignment: Qt.AlignVCenter
            Layout.topMargin: 12
            Layout.bottomMargin: 12
            text: "Check library"; objectName: "checkConnectionsButton"
            enabled: !panel.busy && Object.keys(panel.services).some(n => n !== "qBittorrent" && panel.services[n].saved)
            onClicked: { panel.checking = true; controller.checkConnections() }
        }
        ActionButton {
            objectName: "closeConnectionsButton"
            text: "Close"
            Layout.alignment: Qt.AlignVCenter
            Layout.topMargin: 12
            Layout.bottomMargin: 12
            Layout.rightMargin: 20
            onClicked: panel.close()
        }
    }
    component Caption: Label {
        color: Theme.muted
        font.pixelSize: 13
        textFormat: Text.PlainText
        wrapMode: Text.Wrap
        Layout.fillWidth: true
    }
    contentItem: RowLayout {
        spacing: 20
        ColumnLayout {
            Layout.preferredWidth: 190
            Layout.maximumWidth: 190
            Layout.fillHeight: true
            spacing: 6
            Repeater {
                model: ["qBittorrent", "Sonarr", "Radarr", "Jellyfin", "Plex", "Emby", "Seerr"]
                delegate: ActionButton {
                    required property string modelData
                    Layout.fillWidth: true
                    implicitHeight: 48
                    selected: modelData === panel.current && !panel.checking
                    enabled: !panel.busy
                    text: modelData + (panel.services[modelData].saved ? "   ✓" : "")
                    Accessible.name: modelData + ", " + panel.services[modelData].message
                    onClicked: panel.edit(modelData)
                }
            }
            ActionButton {
                Layout.fillWidth: true
                visible: controller.connectionFindings.length > 0 || !!controller.connectionMessage
                selected: panel.checking
                text: "Results (" + controller.connectionFindings.length + ")"
                onClicked: panel.checking = true
            }
            Item { Layout.fillHeight: true }
            Caption { text: "Connections are optional. Saved keys are protected by your Windows account." }
        }
        ColumnLayout {
            Layout.fillWidth: true; Layout.fillHeight: true
            spacing: 10
            TaskProgress { Layout.fillWidth: true }
            ColumnLayout {
                visible: !panel.checking
                Layout.fillWidth: true
                spacing: 9
                RowLayout {
                    Label { text: panel.current; color: Theme.ink; font.pixelSize: 20; font.weight: Font.DemiBold }
                    Item { Layout.fillWidth: true }
                    Label {
                        text: panel.saved.message || ""
                        textFormat: Text.PlainText; wrapMode: Text.Wrap
                        Layout.maximumWidth: 370
                        color: text === "Connected" ? Theme.success : panel.saved.saved ? Theme.warning : Theme.muted
                    }
                }
                Caption {
                    text: panel.torrent ? "Hold unfinished downloads out of scans and sorts."
                        : panel.manager ? "Use the registered folder for matching titles. Review path changes before applying them."
                        : panel.server ? "Check library paths and title IDs after organizing."
                        : "Check whether a title is available, partial or pending."
                }
                Caption {
                    text: panel.ssh ? "Trusted SSH host. Credentials stay on the server."
                        : "Server address. Use HTTPS for hostnames or HTTP for localhost and private IPs."
                          + (panel.current === "Emby" ? "" : " For a trusted SSH host, enter ssh://alias.")
                }
                Field {
                    id: address; objectName: "connectionAddress"
                    Accessible.name: "Server address"; Layout.fillWidth: true
                    placeholderText: "http://127.0.0.1:" + panel.defaults[panel.current][0]
                    enabled: !panel.busy
                }
                RowLayout {
                    visible: !panel.ssh
                    Layout.fillWidth: true
                    ColumnLayout {
                        visible: panel.torrent
                        Layout.fillWidth: true
                        Caption { text: "Web UI username (optional)" }
                        Field { id: username; Accessible.name: "Web UI username"; enabled: !panel.busy; Layout.fillWidth: true }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        Caption { text: panel.torrent ? (username.text ? "Web UI password" : "API token (optional)") : panel.current === "Plex" ? "Plex token" : "API key" }
                        Field {
                            id: secret; objectName: "connectionSecret"
                            Accessible.name: "Connection credential"
                            Layout.fillWidth: true; echoMode: TextInput.Password; enabled: !panel.busy
                            placeholderText: panel.saved.hasSecret && address.text === panel.saved.url ? "Saved · leave blank to keep" : ""
                        }
                    }
                }
                Caption {
                    visible: panel.manager || panel.torrent
                    text: "Enter the same folder as seen by this PC and by " + panel.current + "."
                }
                RowLayout {
                    visible: panel.current !== "Seerr"
                    Layout.fillWidth: true
                    ColumnLayout {
                        Layout.fillWidth: true
                        Caption { text: panel.torrent ? "Downloads folder on this PC" : "Library folder on this PC" }
                        RowLayout {
                            Layout.fillWidth: true
                            Field {
                                id: local; Accessible.name: "Local folder"; Layout.fillWidth: true; enabled: !panel.busy
                                placeholderText: panel.server ? "Optional if paths match" : "\\\\Server\\Share"
                            }
                            ActionButton {
                                text: "Browse"; enabled: !panel.busy
                                onClicked: {
                                    const folder = controller.chooseConnectionFolder(local.text)
                                    if (folder) local.text = folder
                                }
                            }
                        }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        Caption { text: "Same folder on " + panel.current }
                        Field {
                            id: remote; Accessible.name: "Service folder"; Layout.fillWidth: true; enabled: !panel.busy
                            placeholderText: panel.server ? "Optional if paths match" : "/media"
                        }
                    }
                }
                RowLayout {
                    Layout.fillWidth: true
                    ActionButton {
                        text: panel.saved.saved ? "Test and save" : "Connect"
                        objectName: "connectServiceButton"
                        primary: true
                        enabled: !panel.busy && !!address.text.trim() && (!panel.mapping || !!local.text.trim() && !!remote.text.trim())
                            && (panel.ssh || !!secret.text || (panel.saved.hasSecret && address.text === panel.saved.url && username.text === panel.saved.username)
                                || (panel.torrent && !username.text))
                        onClicked: controller.connectService(panel.current, address.text, local.text, remote.text, username.text, secret.text)
                    }
                    ActionButton {
                        text: "Disconnect"; visible: !!panel.saved.saved; enabled: !panel.busy
                        onClicked: { controller.disconnectService(panel.current); panel.edit(panel.current) }
                    }
                    Item { Layout.fillWidth: true }
                    ActionButton {
                        text: "Refresh"; visible: panel.torrent && !!panel.saved.saved; enabled: !panel.busy
                        onClicked: controller.refresh_downloads()
                    }
                }
            }
            Caption {
                visible: panel.checking || (panel.torrent && !!panel.saved.saved)
                text: panel.checking ? controller.connectionMessage : "Unfinished downloads (" + controller.downloads.length + ")"
                font.weight: Font.DemiBold
            }
            ListView {
                id: results
                Layout.fillWidth: true; Layout.fillHeight: true
                clip: true; spacing: 6
                model: panel.checking ? controller.connectionFindings : panel.torrent ? controller.downloads : []
                ScrollBar.vertical: ScrollBar {}
                delegate: Rectangle {
                    id: entry
                    required property var modelData
                    required property int index
                    width: results.width - 12
                    height: contents.implicitHeight + 20
                    color: Theme.field; radius: 9
                    RowLayout {
                        id: contents
                        anchors.left: parent.left; anchors.right: parent.right; anchors.margins: 10
                        anchors.verticalCenter: parent.verticalCenter
                        ColumnLayout {
                            Layout.fillWidth: true; spacing: 4
                            Caption { text: entry.modelData.title; color: Theme.ink; font.weight: Font.DemiBold }
                            Caption { text: entry.modelData.detail }
                            Caption {
                                visible: !panel.checking
                                text: entry.modelData.path || "Outside the mapped folder"
                            }
                            Rectangle {
                                visible: !panel.checking
                                Layout.fillWidth: true; height: 4; radius: 2; color: Theme.line
                                Rectangle { height: 4; radius: 2; color: Theme.progressFill; width: parent.width * (entry.modelData.progress || 0) / 100 }
                            }
                        }
                        ActionButton {
                            visible: !!entry.modelData.repair || !!entry.modelData.rescan
                            enabled: !panel.busy
                            text: entry.modelData.rescan ? "Rescan" : "Fix path"
                            onClicked: controller.preparePathRepair(entry.index)
                        }
                    }
                }
            }
        }
    }
}
