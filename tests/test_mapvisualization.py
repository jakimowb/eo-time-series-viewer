# -*- coding: utf-8 -*-

"""
***************************************************************************

    ---------------------
    Date                 : 30.11.2017
    Copyright            : (C) 2017 by Benjamin Jakimow
    Email                : benjamin jakimow at geo dot hu-berlin dot de
***************************************************************************
*                                                                         *
*   This program is free software; you can redistribute it and/or modify  *
*   it under the terms of the GNU General Public License as published by  *
*   the Free Software Foundation; either version 2 of the License, or     *
*   (at your option) any later version.                                   *
*                                                                         *
***************************************************************************
"""
import logging
import os
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import numpy as np

from eotimeseriesviewer import initAll
from eotimeseriesviewer.force import FORCEUtils
from eotimeseriesviewer.forceinputs import FindFORCEProductsTask
from eotimeseriesviewer.main import EOTimeSeriesViewer
from eotimeseriesviewer.mapcanvas import MapCanvas
from eotimeseriesviewer.mapvisualization import MapView, MapViewDock, MapViewFrame, MapViewTitleLabel, \
    MapViewTitlePosition, MapViewTitleVisibility, MapWidget
from eotimeseriesviewer.qgispluginsupport.qps.layerproperties import rendererFromXml, rendererToXml
from eotimeseriesviewer.qgispluginsupport.qps.maptools import MapTools
from eotimeseriesviewer.qgispluginsupport.qps.utils import bandClosestToWavelength, file_search, parseWavelength, \
    SpatialExtent, UnitLookup
from eotimeseriesviewer.sensors import SensorInstrument
from eotimeseriesviewer.settings.settings import EOTSVSettingsManager
from eotimeseriesviewer.tests import EOTSVTestCase, start_app, TestObjects
from eotimeseriesviewer.tests import FORCE_CUBE
from eotimeseriesviewer.timeseries.timeseries import TimeSeries
from example.Images import Img_2014_05_07_LC82270652014127LGN00_BOA
from qgis.PyQt.QtCore import QSize, Qt
from qgis.PyQt.QtGui import QColor, QContextMenuEvent
from qgis.PyQt.QtTest import QSignalSpy, QTest
from qgis.PyQt.QtWidgets import QApplication, QGridLayout, QInputDialog, QLabel, QMenu, QPushButton, QSpinBox, QWidget
from qgis.PyQt.QtXml import QDomDocument, QDomNode
from qgis.core import QgsFeatureRenderer, QgsHillshadeRenderer, QgsMultiBandColorRenderer, QgsPalettedRasterRenderer, \
    QgsProject, QgsRasterLayer, QgsRasterRenderer, QgsRasterShader, QgsSingleBandColorDataRenderer, \
    QgsSingleBandGrayRenderer, QgsSingleBandPseudoColorRenderer, QgsVectorLayer
from qgis.core import QgsMapLayer, QgsCoordinateTransform, QgsCoordinateReferenceSystem
from qgis.gui import QgsFontButton

logger = logging.getLogger(__name__)

start_app()
initAll()


# @unittest.skip('Not working yet')
class TestMapVisualization(EOTSVTestCase):
    """Test resources work."""

    def assertXmlEqual(self, element1, element2):
        self.assertIsInstance(element1, QDomNode)
        self.assertIsInstance(element2, QDomNode)
        self.assertEqual(element1.nodeName(), element2.nodeName())

        children1 = element1.childNodes()
        children2 = element2.childNodes()
        self.assertEqual(children1.count(), children2.count())
        if children1.count() == 0:
            self.assertEqual(element1.nodeValue(), element2.nodeValue())
        for i in range(children1.count()):
            self.assertXmlEqual(children1.at(i), children2.at(i))

    def setUp(self):
        from eotimeseriesviewer.main import EOTimeSeriesViewer
        eotsv = EOTimeSeriesViewer.instance()
        if isinstance(eotsv, EOTimeSeriesViewer):
            eotsv.close()
            QApplication.processEvents()

    def test_FontButton(self):

        btn = QgsFontButton()
        # c = QgsMapCanvas()
        # c.setCanvasColor(QColor('black'))
        # c.show()
        # btn.setMapCanvas(c)
        tf = btn.textFormat()
        # tf.background().setFillColor(QColor('black'))
        # tf.background().setEnabled(True)
        tf.previewBackgroundColor = lambda: QColor('black')
        btn.setTextFormat(tf)
        btn.show()
        c = QColor('black')
        btn.setStyleSheet('background-color: rgb({}, {}, {});'.format(*c.getRgb()))

        def onChanged():
            # tf = btn.textFormat()

            # font = btn.font()

            # s = ""
            pass

        btn.changed.connect(onChanged)
        self.showGui()

    def test_crs(self):

        transform = QgsCoordinateTransform(QgsCoordinateReferenceSystem("EPSG:3035"),
                                           QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance())

        self.assertTrue(transform.isValid())

    @unittest.skipIf(not isinstance(FORCE_CUBE, Path), 'FORCE_CUBE is undefined')
    def test_load_force_cube(self):
        eotsv = EOTimeSeriesViewer()
        eotsv.ui.show()
        eotsv.mapWidget().setMapsPerMapView(1, 1)
        tiles = [d.name for d in FORCEUtils.tileDirs(FORCE_CUBE)]
        if False and len(tiles) > 2:
            tiles = tiles[:2]
        dateMin = datetime(2020, 1, 1)
        dateMax = datetime(2020, 12, 31)
        task = FindFORCEProductsTask('BOA', FORCE_CUBE,
                                     dateMin=dateMin, dateMax=dateMax, tile_ids=tiles)
        task.run()
        files = task.files()  # [0:100]
        eotsv.addTimeSeriesImages(files)

        self.showGui(eotsv.ui)
        eotsv.close()
        QgsProject.instance().removeAllMapLayers()
        pass

    def test_load_layers_async(self):

        from example.Images import Img_2014_05_07_LC82270652014127LGN00_BOA, Img_2014_03_20_LC82270652014079LGN00_BOA, \
            re_2014_08_17
        from example import examplePoints, exampleNoDataImage
        from eotimeseriesviewer.mapvis.tasks import LoadMapCanvasLayers

        def onExecuted(bool, layers):
            # s = ""
            pass

        raster_sources = {str(Img_2014_05_07_LC82270652014127LGN00_BOA): Img_2014_05_07_LC82270652014127LGN00_BOA,
                          str(Img_2014_03_20_LC82270652014079LGN00_BOA): None,
                          str(re_2014_08_17): {'type': QgsRasterLayer,
                                               'uri': re_2014_08_17,
                                               'providerType': 'gdal'},
                          'nonexistent': {},
                          }

        raster_sources = [
            {'uri': Img_2014_05_07_LC82270652014127LGN00_BOA,
             'legend_layer': 'foobar'},
            {'uri': Img_2014_03_20_LC82270652014079LGN00_BOA,
             'type': QgsRasterLayer,
             'providerType': 'gdal'},
            {'uri': 'does_not_exist'},
        ]

        other_sources = [
            {'uri': examplePoints},
            {'uri': exampleNoDataImage},
        ]

        task = LoadMapCanvasLayers(raster_sources)
        task.setCallback(onExecuted)
        task.run_task_manager()

        for result in task.mResults:
            self.assertIsInstance(result, dict)
            self.assertIn('legend_layer', result)
            self.assertIn('uri', result)
            self.assertIsInstance(result.get('layer'), QgsMapLayer)

        self.assertTrue(len(task.mErrors) == 1)
        self.assertTrue('does_not_exist' in str(task.mErrors))

        task = LoadMapCanvasLayers(other_sources)
        task.run_task_manager()

        results = task.mResults
        self.assertEqual(len(results), 2)
        for result in results:
            lyr = result.get('layer')
            self.assertIsInstance(lyr, QgsMapLayer)
            self.assertTrue(lyr.isValid())

    def test_mapWidget(self):

        TS = TestObjects.createTimeSeries()
        w = MapWidget()
        w.setTimeSeries(TS)

        w.setMapTextFormat(EOTSVSettingsManager.settings().mapTextFormat)
        w.mMapViewColumns = 1
        w.show()

        controllW = QWidget()
        controllW.setLayout(QGridLayout())
        g = controllW.layout()
        self.assertIsInstance(g, QGridLayout)

        def onNMapViews(n):
            mvs = w.mapViews()

            if n < 0:
                return

            if n < len(mvs):
                toRemove = mvs[n:]
                for mv in toRemove:
                    w.removeMapView(mv)
            elif n > len(mvs):
                while len(w.mapViews()) < n:
                    mv = MapView()
                    mv.optionShowSensorName.setChecked(True)
                    mv.optionShowMapViewName.setChecked(True)

                    mv.setTitle('MV {}'.format(len(w.mapViews())))
                    w.addMapView(mv)

        btnAMV = QPushButton('Add MapView')
        btnRMV = QPushButton('Remove MapView')
        btnAMV.clicked.connect(lambda: onNMapViews(len(w.mapViews()) + 1))
        btnRMV.clicked.connect(lambda: onNMapViews(len(w.mapViews()) - 1))

        sb = QSpinBox()
        sb.setMinimum(1)
        sb.setMaximum(100)
        sb.setValue(w.mMapViewColumns)
        sb.valueChanged.connect(lambda v: w.setMapsPerMapView(v))

        sbX = QSpinBox()
        sbX.setRange(50, 1000)
        sbX.setSingleStep(50)
        sbX.setValue(w.mMapSize.width())
        sbY = QSpinBox()
        sbY.setRange(50, 1000)
        sbY.setSingleStep(50)
        sbY.setValue(w.mMapSize.height())

        def onMapSizeChanged():

            s = QSize(sbX.value(), sbY.value())
            w.setMapSize(s)

        sbY.valueChanged.connect(onMapSizeChanged)
        sbX.valueChanged.connect(onMapSizeChanged)

        g.addWidget(QLabel('n dates'), 1, 0)
        g.addWidget(sb, 1, 1)
        g.addWidget(btnAMV, 2, 0)
        g.addWidget(btnRMV, 2, 1)

        g.addWidget(QLabel('Map Size'), 3, 0)
        g.addWidget(sbX, 3, 1)
        g.addWidget(sbY, 3, 2)
        controllW.show()

        mv1 = MapView(name='mv1')
        mv2 = MapView(name='mv2')
        mv3 = MapView(name='mv3')
        w.addMapView(mv1)

        if False:
            w.addMapView(mv2)

            self.assertEqual(w.mGrid.rowCount(), 2)
            w.addMapView(mv1)
            self.assertEqual(w.mGrid.rowCount(), 2)
            w.addMapView(mv3)
            self.assertEqual(w.mGrid.rowCount(), 3)
        # w.removeMapView(mv2)
        # self.assertEqual(w.mGrid.rowCount(), 2)
        # self.assertListEqual(w.mMapViews, [mv1, mv3])

        for mv in w.mapViews():
            self.assertIsInstance(mv, MapView)
            mv.setMapInfoExpression('@map_date')

        w.setCurrentDate(TS[0])

        for c in w.mapCanvases():
            c.update()
        self.showGui()
        TS.clear()

    def test_daterange(self):
        ts = TestObjects.createTimeSeries()
        MW = MapWidget()
        MW.setTimeSeries(ts)

        sigRange = None

        def onDateRangeChanged(*new_range):
            nonlocal sigRange
            sigRange = new_range

        MW.sigDateRangeChanged.connect(onDateRangeChanged)

        # show 3 maps
        MW.setMapsPerMapView(3, 1)
        # view: MapView = MW.createMapView('mapview')
        MW.createMapView('mapview')

        sorted_tsds = ts.tsds(sort=True)
        tsd = sorted_tsds[10]

        tsd0 = sorted_tsds[9]
        tsd1 = sorted_tsds[11]

        MW.setCurrentDate(tsd.dtg(), mode='center')
        visible = MW.visibleTSDs()

        d0, d1 = MW.currentDateRange()
        self.assertTrue(len(visible), 3)
        self.assertEqual(d0, tsd0.dtg())
        self.assertEqual(d1, tsd1.dtg())
        self.assertEqual(sigRange, (d0, d1))

        MW.setCurrentDate(tsd.dtg(), mode='start')
        d0, d1 = MW.currentDateRange()
        self.assertTrue(len(visible), 3)
        self.assertEqual(d0, tsd.dtg())
        self.assertEqual(sigRange, (d0, d1))

        MW.setCurrentDate(tsd.dtg(), mode='end')
        d0, d1 = MW.currentDateRange()
        self.assertTrue(len(visible), 3)
        self.assertEqual(d1, tsd.dtg())
        self.assertEqual(sigRange, (d0, d1))

        ts.clear()

    def test_map_view_titles(self):
        widget = MapWidget()
        self.addCleanup(widget.close)
        widget.setTimeSeries(TimeSeries())
        widget.setMapsPerMapView(2, 2)
        first = widget.createMapView('True color')
        second = widget.createMapView('Infrared')
        widget.resize(900, 600)
        widget.show()
        QApplication.processEvents()

        labels = []
        for view in (first, second):
            canvas = view.mapCanvases()[0]
            label = canvas.parentWidget().findChild(MapViewTitleLabel)
            self.assertTrue(label.isVisible())
            self.assertEqual(label.text(), view.title())
            self.assertLess(label.geometry().right(), canvas.x())
            labels.append(label)

        before = [c.geometry() for c in widget.mapCanvases()]
        first.setTitle('A very long title ' * 10)
        QApplication.processEvents()
        self.assertEqual(labels[0].text(), first.title())
        self.assertEqual(labels[0].toolTip(), first.title())
        self.assertEqual(labels[1].text(), second.title())
        self.assertEqual([c.geometry() for c in widget.mapCanvases()], before)

    def test_map_view_title_visibility(self):
        widget = MapWidget()
        self.addCleanup(widget.close)
        ts = TestObjects.createTimeSeries()
        widget.setTimeSeries(ts)
        widget.setCurrentDate(ts[0])
        dock = MapViewDock()
        self.addCleanup(dock.close)
        dock.setMapWidget(widget)
        visibility = dock.comboTitleVisibility
        position = dock.comboTitlePosition
        first = widget.createMapView('True color')
        widget.resize(900, 600)
        widget.show()
        QApplication.processEvents()
        self.assertEqual(visibility.currentData(), MapViewTitleVisibility.Always)
        visibility.setCurrentIndex(visibility.findData(MapViewTitleVisibility.Multiple))
        self.assertTrue(widget.findChild(MapViewTitleLabel).isHidden())
        second = widget.createMapView('Infrared')
        position.setCurrentIndex(position.findData(MapViewTitlePosition.Top))
        QApplication.processEvents()
        canvas = first.mapCanvases()[0]
        label = canvas.parentWidget().title
        self.assertTrue(label.isVisible())
        self.assertLess(label.geometry().bottom(), canvas.y())
        self.assertEqual(label.width(), canvas.parentWidget().layout().contentsRect().width())
        second.setVisibility(False)
        self.assertTrue(label.isVisible())
        second.setVisibility(True)
        widget.moveMapView(second, 0)
        settings = widget.asMap()

        visibility.setCurrentIndex(visibility.findData(MapViewTitleVisibility.Never))
        QApplication.processEvents()
        self.assertFalse(position.isEnabled())
        self.assertEqual(canvas.y(), canvas.parentWidget().layout().contentsRect().top())
        widget.setMapsPerMapView(2, 2)
        labels = widget.findChildren(MapViewTitleLabel)
        self.assertEqual(len(labels), 2)
        self.assertTrue(all(label.isHidden() for label in labels))

        widget.setMapViewTitlePosition(MapViewTitlePosition.Left)
        widget.fromMap(settings)
        self.assertEqual(visibility.currentData(), MapViewTitleVisibility.Multiple)
        self.assertEqual(position.currentData(), MapViewTitlePosition.Top)
        self.assertEqual([v.title() for v in dock.toolBoxMapViews()], ['Infrared', 'True color'])
        self.assertTrue(all(label.isVisible() for label in widget.findChildren(MapViewTitleLabel)))
        widget.removeMapView(widget.mapViews()[0])
        self.assertTrue(widget.findChild(MapViewTitleLabel).isHidden())

        del settings[widget.MKeyTitleVisibility]
        del settings[widget.MKeyTitlePosition]
        settings[widget.MKeyMapViewTitlesVisible] = False
        widget.fromMap(settings)
        self.assertEqual(visibility.currentData(), MapViewTitleVisibility.Never)
        self.assertEqual(position.currentData(), MapViewTitlePosition.Left)
        del settings[widget.MKeyMapViewTitlesVisible]
        widget.fromMap(settings)
        self.assertEqual(visibility.currentData(), MapViewTitleVisibility.Always)
        self.assertTrue(all(label.isVisible() for label in widget.findChildren(MapViewTitleLabel)))
        ts.clear()

    def test_map_view_interactions(self):
        widget = MapWidget()
        self.addCleanup(widget.close)
        widget.setTimeSeries(TimeSeries())
        first = widget.createMapView('True color')
        second = widget.createMapView('Infrared')
        dock = MapViewDock()
        self.addCleanup(dock.close)
        dock.setMapWidget(widget)
        widget.resize(800, 500)
        widget.show()
        QApplication.processEvents()
        frame = first.mapCanvases()[0].parentWidget()
        self.assertIsInstance(frame, MapViewFrame)
        canvas = second.mapCanvases()[1]
        QTest.mouseClick(canvas.viewport(), Qt.MouseButton.LeftButton)
        self.assertIs(widget.currentMapCanvas(), canvas)
        self.assertIs(dock.currentMapView(), second)
        self.assertTrue(canvas.parentWidget().selectionTimer.isActive())
        QTest.mouseClick(frame.title, Qt.MouseButton.LeftButton)
        self.assertIs(dock.currentMapView(), first)
        self.assertIs(widget.currentMapCanvas(), first.mapCanvases()[1])
        self.assertTrue(frame.selectionTimer.isActive())
        self.assertFalse(canvas.parentWidget().selectionTimer.isActive())
        with patch.object(QInputDialog, 'getText', return_value=('RGB', True)):
            QTest.mouseDClick(frame.title, Qt.MouseButton.LeftButton)
        self.assertEqual(first.title(), 'RGB')
        event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, frame.title.rect().center())
        with patch.object(QMenu, 'exec'):
            frame.title.contextMenuEvent(event)
        menu = frame.title.findChild(QMenu)
        self.assertIn(first.actionToggleMapViewHidden, menu.actions())
        self.assertIn(first.actionAddMapLayer, menu.actions())
        self.assertIn('RGB', dock.toolBox.itemText(dock.toolBox.indexOf(first)))
        dock.toolBox.setCurrentWidget(second)
        self.assertIs(widget.currentMapCanvas(), canvas)
        target = frame.title.mapFromGlobal(canvas.mapToGlobal(canvas.rect().center()))
        QTest.mousePress(frame.title, Qt.MouseButton.LeftButton)
        QTest.mouseMove(frame.title, target)
        self.assertTrue(widget.mDropIndicator.isVisible())
        QTest.mouseRelease(frame.title, Qt.MouseButton.LeftButton, pos=target)
        QApplication.processEvents()
        self.assertFalse(widget.mDropIndicator.isVisible())
        self.assertEqual(widget.mapViews(), [second, first])
        self.assertEqual(dock.toolBoxMapViews(), widget.mapViews())
        self.assertIs(dock.currentMapView(), first)
        self.assertIs(widget.mapCanvases()[1], canvas)
        self.assertLess(canvas.parentWidget().y(), frame.y())
        widget.setMapsPerMapView(2, 2)
        self.assertIs(widget.currentMapView(), first)
        self.assertIs(widget.currentMapCanvas(), first.mapCanvases()[1])

    def test_map_view_highlight(self):
        widget = MapWidget()
        self.addCleanup(widget.close)
        widget.setTimeSeries(TimeSeries())
        widget.setMapsPerMapView(2, 2)
        view = widget.addMapView(MapView())
        other = widget.addMapView(MapView())
        widget.resize(900, 600)
        widget.show()
        QApplication.processEvents()

        frame = view.mapCanvases()[0].parentWidget()
        other_frame = other.mapCanvases()[0].parentWidget()
        inactive = other_frame.styleSheet()
        self.assertEqual(frame.styleSheet(), inactive)
        self.assertEqual(frame.frameWidth(), 0)
        canvases = widget.mapCanvases()
        before = [(c.styleSheet(), c.geometry()) for c in canvases]

        self.assertEqual(frame.selectionTimer.interval(), 500)
        expired = QSignalSpy(frame.selectionTimer.timeout)
        widget.setCurrentMapView(view)
        normal = frame.styleSheet()
        self.assertIn('palette(highlight)', normal)
        self.assertTrue(expired.wait(1000))
        self.assertEqual(frame.styleSheet(), inactive)
        self.assertIs(widget.currentMapView(), view)
        widget.setCurrentMapCanvas(view.mapCanvases()[1])
        self.assertFalse(frame.selectionTimer.isActive())
        self.assertEqual([(c.styleSheet(), c.geometry()) for c in canvases], before)

        widget.setCurrentMapView(view)

        view.setHighlighted(timeout=0)
        QApplication.processEvents()
        self.assertIn('solid red', frame.styleSheet())
        self.assertEqual(other_frame.styleSheet(), inactive)
        self.assertEqual([(c.styleSheet(), c.geometry()) for c in canvases], before)

        view.setHighlighted(False)
        self.assertEqual(frame.styleSheet(), normal)

        expired = QSignalSpy(view.mHighlightTimer.timeout)
        view.setHighlighted(timeout=10)
        view.setHighlighted(timeout=0)
        self.assertFalse(view.mHighlightTimer.isActive())
        widget.setCurrentMapView(other)
        self.assertIn('solid red', frame.styleSheet())
        view.setHighlighted(timeout=10)
        self.assertTrue(expired.wait(1000))
        self.assertEqual(frame.styleSheet(), inactive)
        self.assertEqual(other_frame.styleSheet(), normal)
        view.setVisibility(False)
        view.setHighlighted(timeout=0)
        widget.setMapsPerMapView(1, 1)
        frame = view.mapCanvases()[0].parentWidget()
        self.assertTrue(frame.isHidden())
        view.setVisibility(True)
        self.assertTrue(frame.isVisible())
        self.assertIn('solid red', frame.styleSheet())
        view.setHighlighted(False)
        self.assertEqual(frame.styleSheet(), inactive)

    def test_map_canvas_spacing(self):
        widget = MapWidget()
        self.addCleanup(widget.close)
        widget.setTimeSeries(TimeSeries())
        widget.setMapsPerMapView(2, 2)
        widget.setMapSize(QSize(25, 25))
        widget.addMapView(MapView())
        widget.resize(900, 600)
        widget.show()
        QApplication.processEvents()

        first, right, below, _ = [
            canvas.viewport().geometry().translated(canvas.pos()) for canvas in widget.mapCanvases()
        ]
        self.assertEqual(right.left() - first.right() - 1, 1)
        self.assertEqual(below.top() - first.bottom() - 1, 1)

    def test_auto_map_size(self):
        widget = MapWidget()
        self.addCleanup(widget.close)
        widget.setTimeSeries(TimeSeries())
        widget.addMapView(MapView())
        dock = MapViewDock()
        self.addCleanup(dock.close)
        dock.setMapWidget(widget)
        self.assertTrue(dock.checkBoxAutoMapSize.isChecked())
        self.assertFalse(dock.spinBoxMapSizeX.isEnabled())
        self.assertFalse(dock.spinBoxMapSizeY.isEnabled())
        dock.sbMapViewColumns.setValue(2)
        dock.sbMapViewRows.setValue(2)
        dock.btnApplySizeChanges.click()
        widget.resize(900, 600)
        widget.show()

        def check_grid():
            QApplication.processEvents()
            frame = widget.gridFrame()
            self.assertEqual(frame.width(), widget.contentsRect().width())
            self.assertEqual(frame.y(), widget.contentsRect().top())
            self.assertEqual(frame.geometry().bottom() + 1, widget.horizontalLayout.geometry().top())
            visible = [c for c in widget.mapCanvases() if c.isVisible()]
            group = visible[0].parentWidget()
            self.assertEqual(group.geometry(), frame.rect())
            first, right, below, last = [c.geometry() for c in visible]
            title = group.findChild(MapViewTitleLabel).geometry()
            self.assertEqual(title.united(last), group.layout().contentsRect())
            self.assertEqual(title.top(), first.top())
            self.assertEqual(title.bottom(), below.bottom())
            self.assertEqual(first.left() - title.right() - 1, 1)
            self.assertEqual(right.left() - first.right() - 1, 1)
            self.assertEqual(below.top() - first.bottom() - 1, 1)
            self.assertLessEqual(abs(first.width() - right.width()), 1)
            self.assertLessEqual(abs(first.height() - below.height()), 1)

        check_grid()
        canvas = widget.mapCanvases()[0]
        extent = canvas.extent()
        widget.resize(650, 430)
        check_grid()
        widget.resize(900, 600)
        check_grid()
        self.assertEqual(canvas.extent(), extent)

        second = MapView()
        widget.addMapView(second)
        QApplication.processEvents()
        self.assertLess(widget.mapCanvases()[0].height(), widget.gridFrame().height() / 3)
        first_group = widget.mapCanvases()[0].parentWidget()
        second_group = widget.mapViewCanvases(second)[0].parentWidget()
        self.assertTrue(all(c.parentWidget() is second_group for c in widget.mapViewCanvases(second)))
        self.assertLess(first_group.geometry().bottom(), second_group.y())
        self.assertEqual(first_group.frameWidth(), 0)
        second.setVisibility(False)
        check_grid()
        self.assertFalse(second_group.isVisible())

        dock.checkBoxAutoMapSize.click()
        self.assertTrue(dock.spinBoxMapSizeX.isEnabled())
        dock.spinBoxMapSizeX.setValue(160)
        self.assertEqual(dock.spinBoxMapSizeY.value(), 160)
        dock.checkBoxKeepSubsetAspectRatio.click()
        self.assertTrue(dock.spinBoxMapSizeY.isEnabled())
        dock.spinBoxMapSizeY.setValue(120)
        dock.btnApplySizeChanges.click()
        widget.resize(800, 500)
        QApplication.processEvents()
        for canvas in widget.mapCanvases():
            self.assertEqual(canvas.size(), QSize(160, 120))
        dock.checkBoxAutoMapSize.click()
        check_grid()

    def test_map_size_settings(self):
        widget = MapWidget()
        self.addCleanup(widget.close)
        ts = TestObjects.createTimeSeries()
        widget.setTimeSeries(ts)
        widget.setCurrentDate(ts[0])
        widget.setMapSize(QSize(150, 100))
        fixed = widget.asMap()
        widget.setAutoMapSize(True)
        automatic = widget.asMap()
        widget.fromMap(fixed)
        self.assertFalse(widget.autoMapSize())
        widget.fromMap(automatic)
        self.assertTrue(widget.autoMapSize())
        self.assertEqual(widget.mapSize(), QSize(150, 100))
        del fixed[widget.MKeyAutoMapSize]
        widget.fromMap(fixed)
        self.assertFalse(widget.autoMapSize())
        widget.addMapView(MapView())
        self.assertEqual(widget.mapCanvases()[0].size(), QSize(150, 100))
        ts.clear()

    def test_mapview(self):
        TS = TestObjects.createTimeSeries()
        lyr = TestObjects.createVectorLayer()
        lyr.setName('Layer1 NAME')
        lyr2 = TestObjects.createVectorLayer()
        lyr2.setName('Layer2 name')

        QgsProject.instance().addMapLayers([lyr, lyr2])

        mapview = MapView()

        self.assertEqual([], mapview.sensors())

        for sensor in TS.sensors():
            self.assertIsInstance(sensor, SensorInstrument)
            mapview.addSensor(sensor)
        mapview.addLayer(lyr)
        mapview.addLayer(lyr2)
        self.assertEqual(TS.sensors(), mapview.sensors())

        MW = MapWidget()
        MW.setTimeSeries(TS)
        tsd = TS.tsds(sort=True)[0]
        MW.setMapsPerMapView(3, 2)
        MW.addMapView(mapview)
        MW.setCurrentDate(tsd)
        self.taskManagerProcessEvents()
        self.assertTrue(len(MW.mapCanvases()) == 6)

        canvas = MW.mapCanvases()[0]
        self.assertIsInstance(canvas, MapCanvas)
        self.assertEqual(canvas.tsd(), tsd)
        self.assertEqual(canvas.mapView(), mapview)

        self.assertEqual([], canvas.layers())
        canvas.timedRefresh()

        self.assertNotEqual([], canvas.layers())
        layer = canvas.layers()[-1]
        MW.setCrs(layer.crs())
        MW.setSpatialExtent(SpatialExtent.fromLayer(layer))
        self.showGui()
        MW.close()
        QgsProject.instance().removeAllMapLayers()
        TS.clear()

    def test_mapViewDock(self):

        TS = TestObjects.createTimeSeries()
        mw = MapWidget()
        mw.setTimeSeries(TS)
        mw.setMapsPerMapView(1, 2)
        mw.setMapTool(MapTools.CursorLocation)
        dock = MapViewDock()
        self.assertIsInstance(dock, MapViewDock)
        # dock.setTimeSeries(TS)

        dock.setMapWidget(mw)

        tsd = TS[0]
        tss = tsd[0]

        mw.setCurrentDate(tsd)
        mw.setCrs(tss.crs())
        mw.setSpatialExtent(tss.spatialExtent())
        self.showGui([dock, mw])
        TS.clear()

    def test_mapcanvas(self):
        # files = example_raster_files()
        # lyr1 = QgsRasterLayer(files[0])
        m = MapCanvas()
        m.setLayers([])
        self.assertIsInstance(m, MapCanvas)
        m.show()

    def test_virtualLayers(self):
        lyr = TestObjects.createVectorLayer()
        self.assertIsInstance(lyr, QgsVectorLayer)
        # VL = QgsVirtualLayerDefinition()

    def test_bandselection(self):
        lyr = QgsRasterLayer(Img_2014_05_07_LC82270652014127LGN00_BOA)

        wl, wlu = parseWavelength(lyr)
        self.assertIsInstance(wl, np.ndarray)
        self.assertIsInstance(wlu, str)
        wlu = UnitLookup.baseUnit(wlu)
        self.assertEqual(wlu, 'μm')
        refWL = [0.49, 0.56, 0.66, 0.84, 1.65, 2.2]

        self.assertEqual(len(wl), len(refWL))
        for wla, wlb in zip(wl, refWL):
            self.assertAlmostEqual(wla, wlb)

        self.assertEqual(0, bandClosestToWavelength(lyr, 'B'))

    def test_renderer(self):
        styleFiles = file_search(os.path.dirname(__file__), 'style*.txt')

        lyr = QgsRasterLayer(Img_2014_05_07_LC82270652014127LGN00_BOA)
        self.assertIsInstance(lyr, QgsRasterLayer)
        self.assertTrue(lyr.isValid())

        r0 = lyr.renderer()

        xml0 = rendererToXml(r0)
        r0b = rendererFromXml(xml0)
        self.assertTrue(type(r0), type(r0b))

        self.assertIsInstance(r0, QgsMultiBandColorRenderer)

        rasterRenderer = [QgsSingleBandGrayRenderer(r0, 0),
                          r0,
                          QgsPalettedRasterRenderer(r0, 0, [
                              QgsPalettedRasterRenderer.Class(0, QColor('black'), 'class1'),
                              QgsPalettedRasterRenderer.Class(1, QColor('green'), 'class2'),
                          ]),
                          QgsHillshadeRenderer(r0, 0, 0.0, 100.0),
                          QgsSingleBandPseudoColorRenderer(r0, 0, QgsRasterShader(0.0, 255.0)),
                          QgsSingleBandColorDataRenderer(r0, 0),
                          ]

        for r in rasterRenderer:
            r.setInput(lyr.dataProvider())
        vectorRenderer = []  # [QgsSingleSymbolRenderer(QgsLineSymbol()), QgsPointDistanceRenderer()]

        for r1 in rasterRenderer + vectorRenderer:
            print('Test {}'.format(r1.__class__.__name__))
            xml1 = rendererToXml(r1)
            self.assertIsInstance(xml1, QDomDocument)

            r1b = rendererFromXml(xml1)
            self.assertTrue(type(r1) is type(r1b), msg='Failed to reconstruct {r1.__class__.__name__}')

            if isinstance(r1, QgsRasterRenderer):
                self.assertIsInstance(r1b, QgsRasterRenderer)
            elif isinstance(r1, QgsFeatureRenderer):
                self.assertIsInstance(r1b, QgsFeatureRenderer)

            xml2 = rendererToXml(r1b)
            self.assertIsInstance(xml2, QDomDocument)
            self.assertTrue(xml1.toString() == xml2.toString())

            rClone = r1.clone()
            self.assertTrue(type(r1), type(rClone))
            xmlClone = rendererToXml(rClone)
            self.assertIsInstance(xmlClone, QDomDocument)

            self.assertXmlEqual(xml1.firstChild(), xml2.firstChild())
            del rClone, xmlClone

        print('Read style files')
        for path in styleFiles:
            with open(path, encoding='utf8') as f:
                print(path)
                xml = ''.join(f.readlines())
                renderer = rendererFromXml(xml)
                self.assertTrue(renderer is not None)
                self.assertIsInstance(renderer, (QgsRasterRenderer, QgsFeatureRenderer))
        print('Render tests finished')
        lyr.deleteLater()


if __name__ == '__main__':
    unittest.main(buffer=False)
