import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import "."

Dialog {
    id: panel
    objectName: "libraryCheckDialog"
    title: "Check a Jellyfin library"
    anchors.centerIn: parent
    width: Math.min(910, parent.width - 48)
    height: Math.min(720, parent.height - 48)
    modal: true
    padding: 20
    property var results: controller.libraryResults
    property bool busy: controller.state.busy
    property var selection: []
    property bool showGaps: false
    onResultsChanged: selection = []
    onAboutToShow: {
        const jellyfin = controller.connections.Jellyfin
        const requests = controller.connections.Seerr
        if (jellyfin.saved) {
            server.text = jellyfin.url
            local.text = jellyfin.local || (controller.state.inPlace ? controller.state.source : controller.state.destination)
            remote.text = jellyfin.remote
        } else if (!local.text) local.text = controller.state.inPlace ? controller.state.source : controller.state.destination
        if (requests.saved) seerr.text = requests.url
    }
    onClosed: {
        key.clear()
        seerrKey.clear()
    }
    contentItem: ColumnLayout {
        spacing: 10
        GridLayout {
            columns: 2
            Layout.fillWidth: true
            columnSpacing: 10
            rowSpacing: 6
            Label { text: "Jellyfin URL"; color: Theme.muted }
            Label { text: "Jellyfin API key"; color: Theme.muted }
            Field { id: server; Accessible.name: "Jellyfin URL"; placeholderText: "https://server:8920"; Layout.fillWidth: true; enabled: !panel.busy }
            Field { id: key; Accessible.name: "Jellyfin API key"; placeholderText: server.text.startsWith("ssh://") ? "Server credentials" : controller.connections.Jellyfin.url === server.text ? "Saved key" : ""; echoMode: TextInput.Password; Layout.fillWidth: true; enabled: !panel.busy }
            Label { text: "Local library folder"; color: Theme.muted }
            Label { text: "Jellyfin server path (optional)"; color: Theme.muted }
            Field { id: local; Accessible.name: "Local library folder"; placeholderText: ""; Layout.fillWidth: true; enabled: !panel.busy }
            Field { id: remote; Accessible.name: "Jellyfin server path if different"; placeholderText: "/media/tv"; Layout.fillWidth: true; enabled: !panel.busy }
        }
        RowLayout {
            Layout.fillWidth: true
            ActionButton {
                objectName: "checkLibraryButton"
                text: "Check library"; primary: true
                enabled: !panel.busy && !!server.text.trim() && (!!key.text.trim() || controller.connections.Jellyfin.url === server.text) && !!local.text.trim()
                onClicked: {
                    panel.selection = []
                    panel.showGaps = false
                    controller.checkLibrary(server.text, key.text, local.text, remote.text)
                }
            }
            Label {
                visible: !panel.busy
                text: panel.results.summary || "Checks files, matches and aired episodes. Keys are used for this session."
                color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
            }
        }
        TaskProgress { Layout.fillWidth: true }
        RowLayout {
            visible: !!panel.results.summary
            ActionButton { selected: !panel.showGaps; text: "Findings"; onClicked: panel.showGaps = false }
            ActionButton {
                selected: panel.showGaps
                text: "Seerr requests (" + (panel.results.gaps || []).length + ")"
                onClicked: panel.showGaps = true
            }
            Item { Layout.fillWidth: true }
            Field { id: filter; Accessible.name: "Filter findings"; placeholderText: "Filter findings"; visible: !panel.showGaps; Layout.preferredWidth: 230 }
        }
        ListView {
            id: list
            Layout.fillWidth: true; Layout.fillHeight: true
            clip: true; spacing: 5
            model: panel.showGaps ? panel.results.gaps || [] : (panel.results.issues || []).filter(
                r => (r.title + " " + r.kind + " " + r.detail).toLowerCase().includes(filter.text.toLowerCase()))
            ScrollBar.vertical: ScrollBar {}
            delegate: Rectangle {
                id: finding
                required property var modelData
                required property int index
                width: list.width - 14; height: content.implicitHeight + 18
                color: Theme.field; radius: 8
                RowLayout {
                    id: content
                    anchors.left: parent.left; anchors.right: parent.right; anchors.margins: 10
                    anchors.verticalCenter: parent.verticalCenter
                    ChoiceCheck {
                        visible: panel.showGaps
                        Accessible.name: "Request " + finding.modelData.title + " · " + finding.modelData.detail
                        checked: panel.selection.includes(finding.index)
                        enabled: !panel.busy
                        onToggled: panel.selection = checked ? panel.selection.concat([finding.index])
                            : panel.selection.filter(i => i !== finding.index)
                    }
                    ColumnLayout {
                        Layout.fillWidth: true; spacing: 3
                        Label {
                            Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                            text: (finding.modelData.kind ? finding.modelData.kind + " · " : "") + finding.modelData.title
                            color: Theme.ink; font.weight: Font.DemiBold
                        }
                        Label {
                            Layout.fillWidth: true; wrapMode: Text.WrapAnywhere; textFormat: Text.PlainText
                            text: finding.modelData.detail; color: Theme.muted
                        }
                    }
                }
            }
            Label {
                anchors.centerIn: parent
                visible: list.count === 0 && !!panel.results.summary
                color: Theme.muted
                text: panel.showGaps ? "No requestable seasons." : filter.text ? "No matching findings." : "No issues found."
            }
        }
        ColumnLayout {
            visible: panel.showGaps
            Layout.fillWidth: true
            Label {
                text: "Only shows with a TMDb ID can be requested. Seerr requests whole seasons."
                color: Theme.muted; wrapMode: Text.Wrap; Layout.fillWidth: true
            }
            RowLayout {
                ColumnLayout {
                    Layout.fillWidth: true; spacing: 4
                    Label { text: "Seerr URL"; color: Theme.muted }
                    Field { id: seerr; Accessible.name: "Seerr URL"; placeholderText: "https://server:5055"; Layout.fillWidth: true; enabled: !panel.busy }
                }
                ColumnLayout {
                    Layout.fillWidth: true; spacing: 4
                    Label { text: "Seerr API key"; color: Theme.muted }
                    Field { id: seerrKey; Accessible.name: "Seerr API key"; placeholderText: seerr.text.startsWith("ssh://") ? "Server credentials" : controller.connections.Seerr.url === seerr.text ? "Saved key" : ""; echoMode: TextInput.Password; Layout.fillWidth: true; enabled: !panel.busy }
                }
                ActionButton {
                    Layout.alignment: Qt.AlignBottom
                    text: "Review " + panel.selection.length + " selected"; primary: true
                    enabled: !panel.busy && panel.selection.length > 0 && !!seerr.text.trim() && (!!seerrKey.text.trim() || controller.connections.Seerr.url === seerr.text)
                    onClicked: controller.prepareRequests(seerr.text, seerrKey.text, panel.selection)
                }
            }
            Label {
                visible: !!text; text: controller.checkMessage; textFormat: Text.PlainText; color: Theme.ink
                Layout.fillWidth: true; wrapMode: Text.Wrap; maximumLineCount: 4; elide: Text.ElideRight
                ToolTip.visible: messageHover.hovered && truncated; ToolTip.text: text
                HoverHandler { id: messageHover }
            }
        }
        ActionButton { text: "Close"; Layout.alignment: Qt.AlignRight; onClicked: panel.close() }
    }
}
