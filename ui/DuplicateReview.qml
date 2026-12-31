import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import "."

Dialog {
    id: panel
    objectName: "duplicateReviewDialog"
    title: "Compare duplicate videos"
    anchors.centerIn: parent
    width: Math.min(975, parent.width - 48)
    height: Math.min(700, parent.height - 48)
    modal: true
    padding: 20
    property var groups: controller.duplicateResults
    property var group: groups[selector.currentIndex] || null
    property bool busy: controller.state.busy
    onAboutToShow: if (!groups.length) controller.compareDuplicates()
    contentItem: ColumnLayout {
        spacing: 12
        RowLayout {
            Layout.fillWidth: true
            SelectBox {
                id: selector
                Layout.fillWidth: true
                model: panel.groups
                textRole: "title"
                enabled: !panel.busy
            }
            ActionButton { text: "Check again"; enabled: !panel.busy; onClicked: controller.compareDuplicates() }
        }
        TaskProgress { Layout.fillWidth: true }
        Label {
            visible: !panel.busy
            text: panel.group ?
                "Playback samples cover the start, middle and end. Subtitle timing compares audio against the suggested copy." :
                "No duplicate matches are ready for review."
            Layout.fillWidth: true; wrapMode: Text.Wrap; color: Theme.muted; textFormat: Text.PlainText
        }
        ListView {
            id: list
            Layout.fillHeight: true; Layout.fillWidth: true
            clip: true; spacing: 8
            model: panel.group ? panel.group.copies : []
            ScrollBar.vertical: ScrollBar {}
            delegate: Rectangle {
                id: version
                required property var modelData
                readonly property bool suggested: panel.group && panel.group.preferred === modelData.uid
                width: list.width - 14; height: content.implicitHeight + 26
                color: Theme.field; radius: 10
                border.color: suggested ? Theme.accent : Theme.line
                RowLayout {
                    id: content
                    anchors.left: parent.left; anchors.right: parent.right; anchors.margins: 13
                    anchors.verticalCenter: parent.verticalCenter
                    ColumnLayout {
                        Layout.fillWidth: true; spacing: 6
                        Label {
                            Layout.fillWidth: true; wrapMode: Text.WrapAnywhere; textFormat: Text.PlainText
                            color: Theme.ink; font.weight: Font.DemiBold; text: version.modelData.path
                        }
                        Label {
                            Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                            color: Theme.muted; text: version.modelData.detail
                        }
                        Label {
                            Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                            visible: !!text; text: version.modelData.tracks; color: Theme.muted
                        }
                        Label {
                            Layout.fillWidth: true; wrapMode: Text.WrapAnywhere; textFormat: Text.PlainText
                            color: Theme.ink; text: version.modelData.timing || "No external subtitles"
                        }
                    }
                    ColumnLayout {
                        Layout.preferredWidth: 158
                        Label {
                            Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter
                            color: version.suggested ? Theme.accentInk : Theme.muted
                            text: version.suggested ? "Suggested copy" : version.modelData.playable ? "Samples passed" : "Check playback"
                        }
                        ActionButton {
                            text: "Preview"; Layout.fillWidth: true; enabled: !panel.busy
                            onClicked: {
                                panel.close()
                                controller.openWizard(version.modelData.uid)
                            }
                        }
                        ActionButton {
                            text: "Keep this copy"; Layout.fillWidth: true; primary: version.suggested
                            enabled: !panel.busy && !controller.state.activeSort
                            onClicked: controller.prepareDuplicate(selector.currentIndex, version.modelData.uid)
                        }
                    }
                }
            }
        }
        ActionButton { text: "Close"; Layout.alignment: Qt.AlignRight; onClicked: panel.close() }
    }
}
