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
import os
import unittest

from osgeo import gdal

from eotimeseriesviewer import initAll
from eotimeseriesviewer.main import EOTimeSeriesViewer, SaveAllMapsDialog
from eotimeseriesviewer.tests import EOTSVTestCase, start_app, TestObjects
from eotimeseriesviewer.timeseries.source import TimeSeriesSource
from eotimeseriesviewer.timeseries.widgets import TimeSeriesDock
from example import examplePoints, exampleLandsat8
from qgis.PyQt.QtCore import QEvent, QObject, Qt
from qgis.PyQt.QtTest import QSignalSpy
from qgis.PyQt.QtWidgets import QApplication
from qgis.core import QgsCoordinateReferenceSystem, QgsProject
from qgis.gui import QgsMapCanvas

start_app()
initAll()


class TestMain(EOTSVTestCase):

    def test_time_series_dock_starts_docked(self):
        floating_on_show = []

        class DockObserver(QObject):
            def eventFilter(self, widget, event):
                if isinstance(widget, TimeSeriesDock) and event.type() == QEvent.Type.Show:
                    floating_on_show.append(widget.isFloating())
                return False

        observer = DockObserver()
        app = QApplication.instance()
        app.installEventFilter(observer)
        self.addCleanup(app.removeEventFilter, observer)
        viewer = EOTimeSeriesViewer()
        try:
            viewer.show()
            dock = viewer.ui.dockTimeSeries
            self.assertTrue(dock.isVisible())
            self.assertEqual(viewer.ui.dockWidgetArea(dock), Qt.DockWidgetArea.BottomDockWidgetArea)
            self.assertTrue(floating_on_show)
            self.assertNotIn(True, floating_on_show)
        finally:
            viewer.close()

    # @unittest.skip('N/A')
    def test_TimeSeriesViewer(self):
        if True:
            from qgis.utils import iface
            c = iface.mapCanvas()
            self.assertIsInstance(c, QgsMapCanvas)

            def onCRSChanged():
                print(f'QGIS MapCanvas CRS changed to {c.mapSettings().destinationCrs().description()}', flush=True)

            c.destinationCrsChanged.connect(onCRSChanged)

            crs = QgsCoordinateReferenceSystem('EPSG:32633')
            c.setDestinationCrs(crs)

        TSV = EOTimeSeriesViewer()
        if True:
            TSV.createMapView('True Color')
            TSV.createMapView('False Color')

            self.assertEqual(len(QgsProject.instance().mapLayers()), 0)
            TSV.loadExampleTimeSeries(loadAsync=True)
            self.taskManagerProcessEvents()

            self.assertEqual(len(QgsProject.instance().mapLayers()), 0)

            if len(TSV.timeSeries()) > 0:
                tsd = TSV.timeSeries()[-1]
                TSV.setCurrentDate(tsd)

            TSV.addVectorData(examplePoints)
            self.assertEqual(len(QgsProject.instance().mapLayers()), 0)

            self.taskManagerProcessEvents()

        self.showGui([TSV.ui])  #

        TSV.close()
        self.assertEqual(len(QgsProject.instance().mapLayers()), 0)
        self.assertEqual(len(TSV.project().mapLayers()), 0)
        # QgsProject.instance().removeAllMapLayers()
        # s = ""

    # @unittest.skip('N/A')

    def test_load_save_ts_definition(self):

        TSV = EOTimeSeriesViewer()
        TSV.loadExampleTimeSeries(loadAsync=False)
        n = len(TSV.timeSeries())
        self.assertGreater(n, 0)
        save_dir = self.createTestOutputDirectory()
        path_ts = save_dir / 'my_timeseries.csv'

        TSV.saveTimeSeriesDefinition(path_ts)

        TSV.timeSeries().clear()
        self.assertTrue(len(TSV.timeSeries()) == 0)

        TSV.loadTimeSeriesDefinition(path_ts, runAsync=False)
        self.assertTrue(len(TSV.timeSeries()) == n)

        TSV.close()
        QgsProject.instance().removeAllMapLayers()

    def test_example_data_preserves_qgis_crs(self):
        from qgis.utils import iface

        project = QgsProject.instance()
        canvas = iface.mapCanvas()
        self.addCleanup(project.setDirty, project.isDirty())
        self.addCleanup(canvas.setDestinationCrs, canvas.mapSettings().destinationCrs())
        self.addCleanup(project.setCrs, project.crs())
        host_crs = QgsCoordinateReferenceSystem('EPSG:32633')
        project.setCrs(host_crs)
        canvas.setDestinationCrs(host_crs)
        project_changes = QSignalSpy(project.crsChanged)
        canvas_changes = QSignalSpy(canvas.destinationCrsChanged)

        viewer = EOTimeSeriesViewer()
        try:
            viewer.show()
            viewer.ui.actionAddTSExample.trigger()
            self.taskManagerProcessEvents()
            viewer.applyAllVisualChanges()
            self.assertEqual(project.crs(), host_crs)
            self.assertEqual(canvas.mapSettings().destinationCrs(), host_crs)
            self.assertEqual(len(project_changes), 0)
            self.assertEqual(len(canvas_changes), 0)
            self.assertTrue(viewer.mapCanvases())
            for view_canvas in viewer.mapCanvases():
                self.assertEqual(view_canvas.mapSettings().destinationCrs().authid(), 'EPSG:32621')
        finally:
            viewer.close()

    def test_TimeSeriesViewerExampleSources(self):

        self.taskManagerProcessEvents()
        TSV = EOTimeSeriesViewer()
        TSV.mapWidget().setMapsPerMapView(3, 1)
        TSV.loadExampleTimeSeries(loadAsync=True)
        # self.taskManagerProcessEvents()

        self.showGui(TSV.ui)
        TSV.close()
        QgsProject.instance().removeAllMapLayers()

    def test_TimeSeriesViewer_VectorOnly(self):

        eotsv = EOTimeSeriesViewer()
        from example import examplePoints
        eotsv.addVectorData(examplePoints)
        self.showGui(eotsv.ui)

        eotsv.close()

    # @unittest.skip('test')
    def test_TimeSeriesViewerNoSource(self):

        TSV = EOTimeSeriesViewer()

        self.assertIsInstance(TSV, EOTimeSeriesViewer)
        self.showGui(TSV.ui)
        TSV.close()
        QgsProject.instance().removeAllMapLayers()

    # @unittest.skip('test')
    def test_TimeSeriesViewerInvalidSource(self):

        TSV = EOTimeSeriesViewer()
        TSV.loadExampleTimeSeries(loadAsync=False)

        for tss in TSV.timeSeries()[0]:
            tss.mSource = 'missing/source/file'

        self.showGui(TSV.ui)
        TSV.close()
        QgsProject.instance().removeAllMapLayers()

    def test_TimeSeriesViewerBecameInvalidSource(self):

        ds = gdal.Open(exampleLandsat8)
        tss = TimeSeriesSource.fromGDALDataset(ds)
        tss.mSource = 'foobar'
        TSV = EOTimeSeriesViewer()
        TSV.addTimeSeriesImages([tss], loadAsync=False)
        self.showGui(TSV.ui)
        TSV.close()
        QgsProject.instance().removeAllMapLayers()

    # @unittest.skip('test')
    def test_TimeSeriesViewerMultiSource(self):

        TSV = EOTimeSeriesViewer()

        paths = TestObjects.createMultiSourceTimeSeries()
        TSV.addTimeSeriesImages(paths, loadAsync=True)

        self.showGui(TSV.ui)
        TSV.close()
        QgsProject.instance().removeAllMapLayers()

    # @unittest.skip('N/A')
    def test_exportMapsToImages(self):

        d = SaveAllMapsDialog()
        self.assertEqual(d.fileType(), 'PNG')

        dirTestOutput = self.createTestOutputDirectory() / 'test_screenshots'
        os.makedirs(dirTestOutput, exist_ok=True)
        pathTestOutput = dirTestOutput / 'canvas_shots.png'

        TSV = EOTimeSeriesViewer()

        paths = TestObjects.createMultiSourceTimeSeries()
        TSV.addTimeSeriesImages(paths, loadAsync=False)
        self.assertTrue(len(TSV.timeSeries()) > 0)
        TSV.exportMapsToImages(path=pathTestOutput)

        self.showGui(TSV)
        TSV.close()
        QgsProject.instance().removeAllMapLayers()

    # @unittest.skip('test')
    def test_TimeSeriesViewerMassiveSources(self):

        TSV = EOTimeSeriesViewer()

        files = TestObjects.createArtificialTimeSeries(100)
        TSV.addTimeSeriesImages(files, loadAsync=False)

        self.showGui(TSV)
        TSV.close()
        QgsProject.instance().removeAllMapLayers()


if __name__ == '__main__':
    unittest.main()
