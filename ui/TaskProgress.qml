import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import "."

ColumnLayout {
    id: progress
    property var task: controller.operationProgress
    readonly property bool known: task.total > 0
    readonly property bool transfer: task.size > 0
    visible: !!task.title
    spacing: 5

    function bytes(value) {
        if (value >= 1073741824) return (value / 1073741824).toFixed(2) + " GiB"
        if (value >= 1048576) return (value / 1048576).toFixed(1) + " MiB"
        if (value >= 1024) return (value / 1024).toFixed(1) + " KiB"
        return value + " B"
    }

    component Meter: ProgressBar {
        id: bar
        Layout.fillWidth: true
        from: 0; to: 1
        implicitHeight: 6
        background: Rectangle { radius: 3; color: Theme.raised }
        contentItem: Item {
            clip: true
            Rectangle {
                id: fill
                height: parent.height; radius: height / 2
                color: Theme.progressFill
                width: parent.width * (bar.indeterminate ? 0.24 : bar.visualPosition)
                SequentialAnimation on x {
                    running: controller.motionEnabled && bar.visible && bar.indeterminate
                    loops: Animation.Infinite
                    NumberAnimation { from: 0; to: bar.width - fill.width; duration: 1100; easing.type: Easing.InOutQuad }
                    NumberAnimation { to: 0; duration: 1100; easing.type: Easing.InOutQuad }
                    onStopped: fill.x = 0
                }
            }
        }
    }

    RowLayout {
        Layout.fillWidth: true
        Label {
            text: progress.task.title || ""
            color: Theme.ink; font.weight: Font.DemiBold
            Layout.fillWidth: true; elide: Text.ElideRight
        }
        Label {
            objectName: "operationCount"
            text: !progress.task.title ? "" :
                (progress.known ? (progress.task.unit === "bytes" ? progress.bytes(progress.task.completed) + " of " + progress.bytes(progress.task.total)
                    : progress.task.completed + " of " + progress.task.total + " " + progress.task.unit)
                    + " · " + Math.floor(100 * progress.task.completed / progress.task.total) + "%" :
                    progress.task.completed ? progress.task.completed + " " + progress.task.unit + " checked" : "")
                + (progress.task.skipped ? " · " + progress.task.skipped + " skipped" : "")
            color: Theme.muted; font.pixelSize: 13
        }
    }
    Meter {
        objectName: "operationProgressBar"
        indeterminate: !progress.known && controller.motionEnabled
        value: progress.known ? progress.task.completed / progress.task.total : 0
    }
    RowLayout {
        Layout.fillWidth: true
        visible: !!progress.task.name || !!progress.task.detail
        Label {
            text: progress.task.detail || ""
            visible: !!text; color: Theme.muted; font.pixelSize: 12
        }
        Label {
            id: fileName
            objectName: "operationFile"
            text: progress.task.name || ""
            textFormat: Text.PlainText; color: Theme.ink; font.pixelSize: 12
            Layout.fillWidth: true; elide: Text.ElideMiddle
            HoverHandler { id: hover }
            ToolTip.visible: hover.hovered && fileName.truncated
            ToolTip.text: fileName.text
        }
        Label {
            visible: progress.transfer
            text: visible ? progress.bytes(progress.task.position) + " / " + progress.bytes(progress.task.size) : ""
            color: Theme.muted; font.pixelSize: 12
        }
    }
    Meter {
        objectName: "fileProgressBar"
        visible: progress.transfer
        value: progress.transfer ? progress.task.position / progress.task.size : 0
        implicitHeight: 4
    }
}
