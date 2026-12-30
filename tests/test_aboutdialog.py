import unittest

from qgis.PyQt.QtCore import QPoint
from qgis.PyQt.QtGui import QColor, QPalette
from qgis.PyQt.QtWidgets import QDialog
from eotimeseriesviewer.about import AboutDialogUI
from eotimeseriesviewer.tests import EOTSVTestCase, start_app

start_app()


class TestCasesAboutDialog(EOTSVTestCase):

    def test_top_info_follows_frame_palette(self):
        dialog = AboutDialogUI()
        self.addCleanup(dialog.close)
        dialog.setStyleSheet('QTextBrowser { background: white; color: black; }')
        dialog.show()
        frame = dialog.topFrame
        frame.setAutoFillBackground(True)
        browser = dialog.tbTopInfo
        for background, foreground in [('#232734', '#fafafa'), ('#fcfcfa', '#142234')]:
            with self.subTest(background=background):
                palette = frame.palette()
                palette.setColor(frame.backgroundRole(), QColor(background))
                palette.setColor(frame.foregroundRole(), QColor(foreground))
                frame.setPalette(palette)
                image = frame.grab().toImage()
                point = browser.viewport().mapTo(frame, QPoint(1, 1)) * image.devicePixelRatio()
                self.assertEqual(image.pixelColor(point), QColor(background))
                self.assertEqual(browser.palette().color(QPalette.ColorRole.Text), QColor(foreground))

    def test_AboutDialog(self):
        dialog = AboutDialogUI()

        self.assertIsInstance(dialog, QDialog)
        self.showGui(dialog)


if __name__ == '__main__':
    unittest.main()
