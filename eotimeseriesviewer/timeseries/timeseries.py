# -*- coding: utf-8 -*-
"""
/***************************************************************************
                              EO Time Series Viewer
                              -------------------
        begin                : 2015-08-20
        git sha              : $Format:%H$
        copyright            : (C) 2017 by HU-Berlin
        email                : benjamin.jakimow@geo.hu-berlin.de
 ***************************************************************************/

/***************************************************************************
 *                                                                         *
 *   This program is free software; you can redistribute it and/or modify  *
 *   it under the terms of the GNU General Public License as published by  *
 *   the Free Software Foundation; either version 2 of the License, or     *
 *   (at your option) any later version.                                   *
 *                                                                         *
 ***************************************************************************/
"""
import datetime
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any, Iterator, List, Optional, Set, Union, Dict, Tuple, Generator

import numpy as np
from osgeo import gdal
from qgis.PyQt.QtCore import pyqtSignal, QAbstractItemModel, QDateTime, QModelIndex, Qt
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import QTreeView
from qgis.PyQt.QtXml import QDomDocument
from qgis.core import Qgis, QgsApplication, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsDateTimeRange, \
    QgsRasterLayer, QgsRectangle, QgsTask, QgsProcessingFeedback, QgsProcessingMultiStepFeedback, \
    QgsTaskManager, QgsProviderSublayerDetails, QgsSpatialIndex
from qgis.core import QgsAbstractFeatureIterator, QgsFeature, QgsFeatureIterator, QgsFeatureRequest, QgsProject

from eotimeseriesviewer import messageLog
from eotimeseriesviewer.dateparser import DateTimePrecision, ImageDateUtils
from eotimeseriesviewer.qgispluginsupport.qps.utils import relativePath, SpatialExtent
from eotimeseriesviewer.sensors import sensorIDtoProperties, SensorInstrument, SensorMatching, sensorIDfromMap
from eotimeseriesviewer.settings.settings import EOTSVSettingsManager
from eotimeseriesviewer.timeseries.source import SourceLoadingContext, TimeSeriesDate, TimeSeriesSource
from eotimeseriesviewer.timeseries.tasks import TimeSeriesFindOverlapTask, TimeSeriesLoadingTask
from eotimeseriesviewer.utils import findNearestDateIndex

logger = logging.getLogger(__name__)
gdal.SetConfigOption('VRT_SHARED_SOURCE', '0')  # !important. really. do not change this.

DEFAULT_CRS = 'EPSG:4326'

LUT_WAVELENGTH_UNITS = {}
for siUnit in [r'nm', r'μm', r'mm', r'cm', r'dm']:
    LUT_WAVELENGTH_UNITS[siUnit] = siUnit
LUT_WAVELENGTH_UNITS[r'nanometers'] = r'nm'
LUT_WAVELENGTH_UNITS[r'micrometers'] = r'μm'
LUT_WAVELENGTH_UNITS[r'um'] = r'μm'
LUT_WAVELENGTH_UNITS[r'millimeters'] = r'mm'
LUT_WAVELENGTH_UNITS[r'centimeters'] = r'cm'
LUT_WAVELENGTH_UNITS[r'decimeters'] = r'dm'


def transformGeometry(geom, crsSrc, crsDst, trans=None):
    if trans is None:
        if not isinstance(crsSrc, QgsCoordinateReferenceSystem):
            raise TypeError(f'Expected crsSrc to be QgsCoordinateReferenceSystem, got {type(crsSrc).__name__}')
        if not isinstance(crsDst, QgsCoordinateReferenceSystem):
            raise TypeError(f'Expected crsDst to be QgsCoordinateReferenceSystem, got {type(crsDst).__name__}')
        return transformGeometry(geom, None, None, trans=QgsCoordinateTransform(crsSrc, crsDst))
    else:
        if not isinstance(trans, QgsCoordinateTransform):
            raise TypeError(f'Expected trans to be QgsCoordinateTransform, got {type(trans).__name__}')
        return trans.transform(geom)


METRIC_EXPONENTS = {
    "nm": -9, "um": -6, "mm": -3, "cm": -2, "dm": -1, "m": 0, "hm": 2, "km": 3
}
# add synonyms
METRIC_EXPONENTS['nanometers'] = METRIC_EXPONENTS['nm']
METRIC_EXPONENTS['micrometers'] = METRIC_EXPONENTS['um']
METRIC_EXPONENTS['millimeters'] = METRIC_EXPONENTS['mm']
METRIC_EXPONENTS['centimeters'] = METRIC_EXPONENTS['cm']
METRIC_EXPONENTS['decimeters'] = METRIC_EXPONENTS['dm']
METRIC_EXPONENTS['meters'] = METRIC_EXPONENTS['m']
METRIC_EXPONENTS['hectometers'] = METRIC_EXPONENTS['hm']
METRIC_EXPONENTS['kilometers'] = METRIC_EXPONENTS['km']


def convertMetricUnit(value, u1, u2):
    if u1 not in METRIC_EXPONENTS:
        raise ValueError('Unknown source unit')
    if u2 not in METRIC_EXPONENTS:
        raise ValueError('Unknown target unit')

    e1 = METRIC_EXPONENTS[u1]
    e2 = METRIC_EXPONENTS[u2]

    return value * 10 ** (e1 - e2)


def getDS(pathOrDataset) -> Optional[gdal.Dataset]:
    """
    Returns a gdal.Dataset
    :param pathOrDataset: str | gdal.Dataset | QgsRasterLayer | None
    :return:
    """
    if isinstance(pathOrDataset, QgsRasterLayer):
        return getDS(pathOrDataset.source())
    elif isinstance(pathOrDataset, gdal.Dataset):
        return pathOrDataset
    elif isinstance(pathOrDataset, str):
        ds = gdal.Open(pathOrDataset)
        if not isinstance(ds, gdal.Dataset):
            raise TypeError(f'Expected ds to be gdal.Dataset, got {type(ds).__name__}')
        return ds
    else:
        return None


class _SourceFeatureIterator(QgsAbstractFeatureIterator):
    """Stream source footprints into the QGIS bulk-loading R-tree constructor."""

    def __init__(self, sources):
        super().__init__(QgsFeatureRequest())
        self.sources = sources
        self.rewind()

    def rewind(self) -> bool:
        self.iterator = iter(self.sources)
        return True

    def close(self) -> bool:
        self.iterator = iter(())
        return True

    def fetchFeature(self, feature: QgsFeature) -> bool:
        source = next(self.iterator, None)
        if source is None:
            return False
        feature.setId(hash(source))
        feature.setGeometry(source.geometry())
        return True


class TimeSeries(QAbstractItemModel):
    """
    The sorted list of data sources that specify the time series
    """

    sigTimeSeriesDatesAdded = pyqtSignal(list)
    sigTimeSeriesDatesRemoved = pyqtSignal(list)

    sigLoadingTaskFinished = pyqtSignal()
    sigFindOverlapTaskFinished = pyqtSignal()

    sigSensorAdded = pyqtSignal(SensorInstrument)
    sigSensorRemoved = pyqtSignal(SensorInstrument)
    sigSensorNameChanged = pyqtSignal(SensorInstrument)

    sigSourcesAdded = pyqtSignal(list)
    sigSourcesRemoved = pyqtSignal(list)

    sigVisibilityChanged = pyqtSignal()
    sigProgress = pyqtSignal(float)
    sigMessage = pyqtSignal(str, Qgis.MessageLevel)
    _sep = ';'

    cDate = 0
    cSensor = 1
    cNS = 2
    cNL = 3
    cNB = 4
    cCRS = 5
    cImages = 6

    def __init__(self, imageFiles=None, parent=None):
        super(TimeSeries, self).__init__(parent=parent)

        self.mTSDs: Dict[Tuple[QDateTime, SensorInstrument], TimeSeriesDate] = {}
        self._dateRows: List[TimeSeriesDate] = []
        self.mTSS: Dict[str, TimeSeriesSource] = {}
        self.mTSS2TSD: Dict[str, TimeSeriesDate] = {}
        self.mTSS2Sensor: Dict[str, SensorInstrument] = {}
        self.mSensors: List[SensorInstrument] = []

        # Different source IDs can resolve to the same instrument under the matching flags.
        self.mSensorCache: Dict[str, SensorInstrument] = {}

        self.mShape = None
        self.mTreeView: Optional[QTreeView] = None
        self.mDateTimePrecision = DateTimePrecision.Day
        self.mSensorMatchingFlags = SensorMatching.PX_DIMS

        self._spatialIndex: Optional[QgsSpatialIndex] = None

        self.mVisibleDates: Set[TimeSeriesDate] = set()

        self.mColumnNames = {
            self.cDate: 'Date-Time',
            self.cSensor: 'Sensor',
            self.cNS: 'ns',
            self.cNB: 'nb',
            self.cNL: 'nl',
            self.cCRS: 'CRS',
            self.cImages: 'Source Image(s)'
        }
        self.mColumnToolTip = {
            self.cDate: 'Date and time of observation, grouped by sensor',
            self.cSensor: 'Sensor or product type',
            self.cNS: 'Number of raster samples / pixel in x direction',
            self.cNB: 'Number of raster bands',
            self.cNL: 'Number of raster lines / pixel in y direction',
            self.cCRS: 'Coordinate Reference System of the raster source',
            self.cImages: 'Source image(s) of the time series'
        }
        self.mRootIndex = QModelIndex()
        self.mTasks = dict()

        if imageFiles is not None:
            self.addSourceInputs(imageFiles)

    def focusVisibility(self,
                        ext: SpatialExtent,
                        date_of_interest: Optional[QDateTime] = None,
                        runAsync: bool = True):
        """
        Changes TSDs visibility according to its intersection with a SpatialExtent
        :param date_of_interest:
        :type date_of_interest:
        :param ext: SpatialExtent
        """
        if not isinstance(ext, SpatialExtent):
            raise TypeError(f'Expected ext to be SpatialExtent, got {type(ext).__name__}')

        sources = list(self.sources())

        if len(sources) > 0:
            settings = EOTSVSettingsManager.settings()
            qgsTask = TimeSeriesFindOverlapTask(ext,
                                                sources,
                                                date_of_interest=date_of_interest,
                                                n_threads=settings.qgsTaskFileReadingThreads,
                                                sample_size=settings.rasterOverlapSampleSize)

            qgsTask.sigTimeSeriesSourceOverlap.connect(self.onFoundOverlap)
            qgsTask.progressChanged.connect(self.sigProgress.emit)
            qgsTask.executed.connect(self.onTaskFinished)

            self.mTasks[id(qgsTask)] = qgsTask

            if runAsync:
                tm: QgsTaskManager = QgsApplication.taskManager()
                # stop previous tasks, allow running one only
                for t in tm.tasks():
                    if isinstance(t, TimeSeriesFindOverlapTask):
                        t.cancel()
                tm.addTask(qgsTask)
            else:
                qgsTask.run_serial()

    def onFoundOverlap(self, results: dict):

        reset = False
        for uri, b in results.items():
            tss = self.mTSS.get(uri)
            if isinstance(tss, TimeSeriesSource) and tss.isVisible() != b:
                tss.setIsVisible(b)
                reset = True

        if reset:
            # idx0 = self.index(rowMin, 0)
            # idx1 = self.index(rowMax, 0)
            idx0 = self.index(0, 0)
            idx1 = self.index(len(self.mTSDs) - 1, 0)
            self.dataChanged.emit(idx0, idx1, [Qt.ItemDataRole.CheckStateRole])

    def setVisibleDates(self, tsds: list):
        """
        Sets the TimeSeriesDates currently shown
        :param tsds: [list-of-TimeSeriesDate]
        """
        self.mVisibleDates.clear()
        self.mVisibleDates.update(tsds)
        if self.rowCount() == 0:
            return

        idx1 = self.index(0, 0)
        idx2 = self.index(self.rowCount() - 1, self.columnCount() - 1)
        # force reset of background color
        self.dataChanged.emit(idx1, idx2, [Qt.ItemDataRole.BackgroundRole])

    def findMatchingSensor(self, sensorID: Union[str, tuple, dict]) -> Optional[SensorInstrument]:
        if isinstance(sensorID, str):
            cached = self.mSensorCache.get(sensorID)
            if cached is not None:
                return cached
            nb, px_size_x, px_size_y, dt, wl, wlu, name = sensorIDtoProperties(sensorID)
        elif isinstance(sensorID, tuple):
            if len(sensorID) != 7:
                raise ValueError('Expected seven sensor ID components')
            nb, px_size_x, px_size_y, dt, wl, wlu, name = sensorID
        else:
            raise NotImplementedError()

        flags = self.mSensorMatchingFlags
        dimensions = (nb, px_size_x, px_size_y, dt)
        for sensor in self.mSensors:
            if flags & SensorMatching.PX_DIMS:
                if dimensions != (sensor.nb, sensor.px_size_x, sensor.px_size_y, sensor.dataType):
                    continue
            if flags & SensorMatching.NAME and sensor.mNameOriginal != name:
                continue
            if flags & SensorMatching.WL and (wlu != sensor.wlu or not np.array_equal(wl, sensor.wl)):
                continue

            if isinstance(sensorID, str):
                self.mSensorCache[sensorID] = sensor
            return sensor

        return None

    def sensor(self, sensor_id: str) -> SensorInstrument:
        """
        Returns the sensor with sid = sid
        :param sensor_id: str, sensor id
        :return: SensorInstrument
        """
        if not isinstance(sensor_id, str):
            raise TypeError(f'Expected sensor_id to be str, got {type(sensor_id).__name__}')

        nb, px_size_x, px_size_y, dt, wl, wlu, name = sensorIDtoProperties(sensor_id)

        refValues = (nb, px_size_y, px_size_x, dt, wl, wlu, name)
        for sensor in self.sensors():
            sValues = (
                sensor.nb, sensor.px_size_y, sensor.px_size_x, sensor.dataType, sensor.wl, sensor.wlu,
                sensor.mNameOriginal)
            if refValues == sValues:
                return sensor

        return None

    def sensors(self) -> List[SensorInstrument]:
        """
        Returns the list of sensors derived from the TimeSeries data sources
        :return: [list-of-SensorInstruments]
        """
        return self.mSensors[:]

    def loadFromFile(self, path: Union[str, Path], n_max=None, runAsync: bool = None):
        """
        Loads a CSV file with source images of a TimeSeries
        :param path: str, Path of CSV file
        :param n_max: optional, maximum number of files to load
        :param runAsync: optional,
        """

        images = self.sourcesFromFile(path)

        if n_max:
            n_max = min([len(images), n_max])
            images = images[0:n_max]

        self.addSourceInputs(images, runAsync=runAsync)

    @classmethod
    def sourcesFromFile(cls, path: Union[str, Path]) -> List[Union[str, TimeSeriesSource]]:
        path = Path(path)
        refDir = Path(path).parent
        images = []
        # masks = []

        errors = dict()

        if path.suffix in ['.csv', '.txt']:
            with open(path, 'r') as f:
                lines = f.readlines()
                for line in lines:
                    if re.match('^[ ]*[;#&]', line):
                        continue
                    line = line.strip()
                    path = Path(line)
                    if not path.is_absolute():
                        path = refDir / path

                    images.append(path.as_posix())
        elif path.suffix == '.json':

            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
                sensors = data.get('sensors', {})
                # convert JSON str keys ('0') to int (0)
                sensors = {int(k): v for k, v in sensors.items()}

                context = SourceLoadingContext(QgsProject.instance().transformContext())
                for source in data.get('sources', []):

                    path = Path(source['source'])
                    if not path.is_absolute():
                        path = (refDir / path).resolve()
                        source['source'] = str(path)
                    i_sensor = source.get('sensor', None)
                    sid = sensors.get(i_sensor, None)
                    try:
                        tss = TimeSeriesSource.fromMap(source, sid=sid, context=context)
                        if isinstance(tss, TimeSeriesSource):
                            images.append(tss)
                    except Exception as ex:
                        errors[path.as_posix()] = str(ex)
                        pass
        if len(errors) > 0:
            msg = f'Failed to load {len(errors)} source(s):\n'
            for i, (path, ex) in enumerate(errors.items()):
                msg += f'\n\t{i}: {path}\n\t {ex}'
                if i >= 2:
                    msg += '\n    ...'
                    break
            print(msg, file=sys.stderr)
        return images

    def saveToFile(self, path: Union[str, Path], relative_path: bool = True) -> Optional[Path]:
        """
        Saves the TimeSeries sources into a CSV or JSON file
        :param path: str, path of CSV file
        :return: path of CSV file
        """
        if isinstance(path, str):
            path = Path(path)
        if not isinstance(path, Path):
            raise TypeError(f'Expected path to be Path, got {type(path).__name__}')

        if path.suffix not in ['.csv', '.txt', '.json']:
            raise ValueError('Unsupported time series file extension')

        to_write = None

        if path.suffix in ['.csv', '.txt']:
            lines = []
            lines.append('#Time series definition file: {}'.format(np.datetime64('now').astype(str)))
            lines.append('#<image path>')
            for TSD in self:
                if not isinstance(TSD, TimeSeriesDate):
                    raise TypeError(f'Expected TSD to be TimeSeriesDate, got {type(TSD).__name__}')
                for TSS in TSD:
                    uri = TSS.source()
                    if relative_path:
                        uri = relativePath(uri, path.parent)
                    lines.append(str(uri))
            to_write = '\n'.join(lines)
        elif path.suffix == '.json':
            data = self.asMap()
            if relative_path:
                for source in data.get('sources', []):
                    source['source'] = str(relativePath(source['source'], path.parent))

            to_write = json.dumps(data, indent=4, ensure_ascii=False)

        if isinstance(to_write, str):
            with open(path, 'w', newline='\n', encoding='utf-8') as f:
                f.write(to_write)
                messageLog('Time series source images written to {}'.format(path))
            return path
        else:
            return None

    def pixelSizes(self):
        """
        Returns the pixel sizes of all SensorInstruments
        :return: [list-of-QgsRectangles]
        """

        r = []
        for sensor in self.mSensors2TSDs.keys():
            r.append((QgsRectangle(sensor.px_size_x, sensor.px_size_y)))
        return r

    def maxSpatialExtent(self, crs: QgsCoordinateReferenceSystem = None) -> SpatialExtent:
        """
        Returns the maximum SpatialExtent of all images of the TimeSeries
        :param crs: QgsCoordinateSystem to express the SpatialExtent coordinates.
        :return:
        """
        extent = None
        for i, tsd in enumerate(self.mTSDs.values()):
            if not isinstance(tsd, TimeSeriesDate):
                raise TypeError(f'Expected tsd to be TimeSeriesDate, got {type(tsd).__name__}')
            ext = tsd.spatialExtent(crs=crs)
            if isinstance(extent, SpatialExtent):
                extent = extent.combineExtentWith(ext)
            else:
                extent = ext

        return extent

    def setSourceVisibility(self, sources: List[Union[str, TimeSeriesSource, TimeSeriesDate]], b: bool = True):
        """
        Sets the visibility of a list of TimeSeriesSources
        """
        for tsd in sources:
            if isinstance(tsd, TimeSeriesDate):
                for tss in tsd:
                    tss.setIsVisible(b)
                parent = self.tsdToIdx(tsd)
                if parent.isValid() and len(tsd):
                    self.dataChanged.emit(self.index(0, 0, parent), self.index(len(tsd) - 1, 0, parent),
                                          [Qt.ItemDataRole.CheckStateRole])
            elif isinstance(tsd, TimeSeriesSource):
                tsd.setIsVisible(b)
            elif isinstance(tsd, str):
                if s := self.mTSS.get(tsd):
                    s.setIsVisible(b)

        idx0 = self.index(0, 0)
        idx1 = self.index(self.rowCount() - 1, 0)
        self.dataChanged.emit(idx0, idx1, [Qt.ItemDataRole.CheckStateRole])

        self.sigVisibilityChanged.emit()

    def hideTSDs(self, tsds):
        self.setSourceVisibility(tsds, False)

    def spatialIndex(self) -> QgsSpatialIndex:
        """Bulk load on first query, then maintain the index as sources change."""
        if self._spatialIndex is None:
            iterator = _SourceFeatureIterator(self.mTSS.values())
            self._spatialIndex = QgsSpatialIndex(QgsFeatureIterator(iterator))
        return self._spatialIndex

    def sourceCount(self) -> int:
        return len(self.mTSS)

    def _rebuildDateRows(self):
        self._dateRows = list(self.mTSDs.values())
        for row, date in enumerate(self._dateRows):
            date.mRow = row

    def removeTSDs(self, tsds: List[TimeSeriesDate]):
        """Remove dates in descending row order so earlier row numbers stay valid."""
        rows = {}
        for item in tsds:
            date = item.timeSeriesDate() if isinstance(item, TimeSeriesSource) else item
            if isinstance(date, TimeSeriesDate) and date.mTimeSeries is self:
                key = (date.dtg(), date.sensor())
                if self.mTSDs.get(key) is date:
                    rows[date.mRow] = key
        if not rows:
            return

        removed = []
        reset = len(rows) > 20
        if reset:
            self.beginResetModel()
        for row in sorted(rows, reverse=True):
            if not reset:
                self.beginRemoveRows(self.mRootIndex, row, row)
            date = self.mTSDs.pop(rows[row])
            for source in date:
                self._unregisterSource(source.source())
            removed.append(date)
            if not reset:
                self._rebuildDateRows()
                self.endRemoveRows()
        if reset:
            self._rebuildDateRows()
            self.endResetModel()

        self.checkSensorList()
        self.sigTimeSeriesDatesRemoved.emit(removed)

    def sources(self,
                copy: Optional[bool] = False,
                sensor: Optional[SensorInstrument] = None) -> Generator[TimeSeriesSource | Any, Any, None]:
        """
        Returns a flat list of all sources
        :param copy:
        :return:
        """

        if isinstance(sensor, SensorInstrument):
            sid = sensor.id
        else:
            sid = None

        for tss in self.mTSS.values():
            if sid and tss.sid() != sid:
                continue

            if copy:
                tss = tss.clone()

            yield tss

    def tsds(self,
             date: np.datetime64 = None,
             sensor: SensorInstrument = None,
             sort: bool = False) -> List[TimeSeriesDate]:

        """
        Returns a list of TimeSeriesDate of the TimeSeries. By default, all TimeSeriesDate will be returned.
        :param date: numpy.datetime64 to return the TimeSeriesDate for
        :param sensor: SensorInstrument of interest to return the [list-of-TimeSeriesDate] for.
        :param sort: bool to return the list of TimeSeriesDate sorted by time.
        :return: [list-of-TimeSeriesDate]
        """
        tsds = list(self.mTSDs.values())
        if date:
            tsds = [tsd for tsd in tsds if tsd.dtg() == date]
        if sensor:
            tsds = [tsd for tsd in tsds if tsd.sensor() == sensor]
        if sort:
            tsds = sorted(tsds)
        return tsds

    def _clear(self):

        self.mTSS.clear()
        self.mTSS2TSD.clear()
        self.mTSS2Sensor.clear()
        self.mTSDs.clear()
        self._dateRows.clear()
        self._spatialIndex = None
        self.mSensors.clear()
        self.mSensorCache.clear()

    def clear(self):
        """
        Removes all data sources from the TimeSeries (which will be empty after calling this routine).
        """
        allTSDs = list(self.mTSDs.values())
        all_sensors = list(self.mSensors)
        self.beginResetModel()
        self._clear()
        self.endResetModel()
        self.sigTimeSeriesDatesRemoved.emit(allTSDs)
        for s in all_sensors:
            self.sigSensorRemoved.emit(s)

    def addSensors(self, sensors: Union[SensorInstrument, List[SensorInstrument]]) -> List[SensorInstrument]:
        """
        Adds a Sensor
        :param sensors: SensorInstrument or list of SensorInstruments
        """
        if isinstance(sensors, SensorInstrument):
            sensors = [sensors]
        added_sensors = []
        for sensor in sensors:
            if not isinstance(sensor, SensorInstrument):
                raise TypeError(f'Expected sensor to be SensorInstrument, got {type(sensor).__name__}')

            if sensor not in self.mSensors:
                self._connectSensor(sensor)
                self.mSensors.append(sensor)
                self.mSensorCache.clear()
                self.sigSensorAdded.emit(sensor)
                added_sensors.append(sensor)
        return added_sensors

    def _connectSensor(self, sensor: SensorInstrument):
        sensor.sigNameChanged.connect(self.onSensorNameChanged)

    def onSensorNameChanged(self, name: str):
        sensor = self.sender()

        if isinstance(sensor, SensorInstrument) and sensor in self.sensors():
            idx0 = self.index(0, self.cSensor)
            idx1 = self.index(self.rowCount() - 1, self.cSensor)
            self.dataChanged.emit(idx0, idx1)
            self.sigSensorNameChanged.emit(sensor)
        # s = ""

    def checkSensorList(self):
        """
        Removes sensors without linked TSD / no data
        """
        source_sensors = set({s for s in self.mTSS2Sensor.values()})
        to_remove = [s for s in self.sensors() if s not in source_sensors]
        for sensor in to_remove:
            self.removeSensor(sensor)

    def _unregisterSource(self, uri: str):
        source = self.mTSS.pop(uri)
        self.mTSS2Sensor.pop(uri)
        self.mTSS2TSD.pop(uri)
        if self._spatialIndex is not None:
            self._spatialIndex.deleteFeature(source.feature())

    def _removeTSS(self, uri: Union[str, TimeSeriesSource]):
        if isinstance(uri, TimeSeriesSource):
            uri = uri.source()
        self.mTSS2TSD[uri].removeSource(self.mTSS[uri])
        self._unregisterSource(uri)

    def _removeEmptyTSDs(self) -> List[TimeSeriesDate]:
        to_remove = []
        removed_tsds = []
        for k, tsd in self.mTSDs.items():
            if len(tsd) == 0:
                to_remove.append(k)
        for k in to_remove:
            removed_tsds.append(self.mTSDs.pop(k))
        self._rebuildDateRows()
        return removed_tsds

    def removeSensor(self, sensor: SensorInstrument) -> Optional[SensorInstrument]:
        """
        Removes a sensor and all linked images
        :param sensor: SensorInstrument
        :return: SensorInstrument or none, if sensor was not defined in the TimeSeries
        """
        if not isinstance(sensor, SensorInstrument):
            raise TypeError(f'Expected sensor to be SensorInstrument, got {type(sensor).__name__}')
        if sensor in self.mSensors:
            uri_to_remove = [uri for uri, s in self.mTSS2Sensor.items() if sensor == s]
            if uri_to_remove:
                self.beginResetModel()
                for uri in uri_to_remove:
                    self._removeTSS(uri)
                removed_tsds = self._removeEmptyTSDs()
            self.mSensors.remove(sensor)
            self.mSensorCache.clear()
            if uri_to_remove:
                self.endResetModel()
                self.sigTimeSeriesDatesRemoved.emit(removed_tsds)
            self.sigSensorRemoved.emit(sensor)

            return sensor
        return None

    def addSourceInputs(self,
                        sources: List[Union[str, Path, TimeSeriesSource, gdal.Dataset, QgsRasterLayer]],
                        runAsync: Optional[bool] = None,
                        n_threads: Optional[int] = None):
        """
        Adds source images to the TimeSeries
        :param sources: list of source images, e.g., a list of file paths
        :param runAsync: bool
        :param n_threads:
        """

        if runAsync is None:
            runAsync = EOTSVSettingsManager.settings().qgsTaskAsync

        source_paths = []
        ts_sources = []
        for s in sources:
            path = None
            if isinstance(s, TimeSeriesSource):
                ts_sources.append(s)
                continue
            elif isinstance(s, gdal.Dataset):
                path = s.GetDescription()
            elif isinstance(s, QgsRasterLayer):
                path = s.source()
            elif isinstance(s, QgsProviderSublayerDetails):
                path = s.uri()
            else:
                path = str(s)
            if path:
                source_paths.append(path)

        if len(ts_sources) > 0:
            self.addSources(ts_sources)

        if source_paths:
            source_paths = [path for path in dict.fromkeys(source_paths) if path not in self.mTSS]
            if not source_paths:
                self.sigLoadingTaskFinished.emit()
                return
            if n_threads is None:
                settings = EOTSVSettingsManager.settings()
                n_threads = settings.qgsTaskFileReadingThreads
            qgsTask = TimeSeriesLoadingTask(source_paths,
                                            description=f'Load {len(source_paths)} images',
                                            n_threads=n_threads)

            qgsTask.imagesLoaded.connect(self.addSources)
            qgsTask.progressChanged.connect(self.sigProgress.emit)
            qgsTask.executed.connect(self.onTaskFinished)

            self.mTasks[id(qgsTask)] = qgsTask

            if runAsync:
                tm: QgsTaskManager = QgsApplication.taskManager()
                if not isinstance(tm, QgsTaskManager):
                    raise TypeError(f'Expected tm to be QgsTaskManager, got {type(tm).__name__}')
                tm.addTask(qgsTask)
            else:
                qgsTask.run_serial()

    def onRemoveTask(self, key):
        # print(f'remove {key}', flush=True)
        if isinstance(key, QgsTask):
            key = id(key)
        if key in self.mTasks.keys():
            self.mTasks.pop(key)

    def onTaskFinished(self, success, task: QgsTask):
        # print(':: onAddSourcesAsyncFinished')
        if isinstance(task, TimeSeriesLoadingTask):
            if len(task.invalidSources()) > 0:
                info = ['Unable to load {} data source(s):'.format(len(task.mInvalidSources))]
                for (s, ex) in task.mInvalidSources:
                    info.append('Path="{}"\nError="{}"'.format(str(s), str(ex).replace('\n', ' ')))
                info = '\n'.join(info)
                messageLog(info, Qgis.MessageLevel.Critical)

            self.sigLoadingTaskFinished.emit()

        elif isinstance(task, TimeSeriesFindOverlapTask):
            # if success:
            #    intersections = task.intersections()
            #    if len(intersections) > 0:
            #        self.onFoundOverlap(intersections)
            self.sigFindOverlapTaskFinished.emit()
        self.onRemoveTask(task)

    def addSources(self, tss: Union[TimeSeriesSource, List[TimeSeriesSource]]):
        """Insert new sources in acquisition order, keeping the first source for each URI."""
        if isinstance(tss, TimeSeriesSource):
            tss = [tss]
        elif not isinstance(tss, list):
            raise TypeError(f'Expected tss to be list, got {type(tss).__name__}')

        pending = {}
        context = None
        for source in tss:
            if isinstance(source, dict):
                if context is None:
                    context = SourceLoadingContext(QgsProject.instance().transformContext())
                source = TimeSeriesSource.fromMap(source, context=context)
            if not isinstance(source, TimeSeriesSource):
                raise TypeError(f'Expected source to be TimeSeriesSource, got {type(source).__name__}')
            uri = source.source()
            if uri not in self.mTSS:
                pending.setdefault(uri, source)
        if not pending:
            return

        # Populate new dates off-model. Existing dates require child row notifications.
        new_dates = {}
        additions = {}
        for source in sorted(pending.values(), key=TimeSeriesSource.dtg):
            dtr = ImageDateUtils.dateRange(source.dtg(), self.mDateTimePrecision)
            sid = source.sid()
            sensor = self.findMatchingSensor(sid)
            if sensor is None:
                sensor = SensorInstrument(sid)
                self.addSensors(sensor)
                self.mSensorCache[sid] = sensor

            key = (dtr.begin(), sensor)
            if key in self.mTSDs:
                additions.setdefault(key, []).append(source)
                continue
            date = new_dates.get(key)
            if date is None:
                date = TimeSeriesDate(dtr, sensor)
                date.mTimeSeries = self
                new_dates[key] = date
            date._appendSource(source)

        for key, sources in additions.items():
            date = self.mTSDs[key]
            parent = self.tsdToIdx(date)
            first = len(date)
            self.beginInsertRows(parent, first, first + len(sources) - 1)
            for source in sources:
                date._appendSource(source)
            self._registerSources(date, sources)
            self.endInsertRows()
            self.dataChanged.emit(parent, self.index(parent.row(), self.cImages),
                                  [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole,
                                   Qt.ItemDataRole.CheckStateRole])

        if new_dates:
            first = len(self)
            self.beginInsertRows(self.mRootIndex, first, first + len(new_dates) - 1)
            self.mTSDs.update(new_dates)
            for date in new_dates.values():
                date.mRow = len(self._dateRows)
                self._dateRows.append(date)
                self._registerSources(date, date.sources())
            self.endInsertRows()
            self.sigTimeSeriesDatesAdded.emit(list(new_dates.values()))

    def _registerSources(self, date: TimeSeriesDate, sources: List[TimeSeriesSource]):
        sensor = date.sensor()
        for source in sources:
            uri = source.source()
            self.mTSS[uri] = source
            self.mTSS2TSD[uri] = date
            self.mTSS2Sensor[uri] = sensor
        if self._spatialIndex is not None:
            self._spatialIndex.addFeatures([source.feature() for source in sources])

    def dateTimePrecision(self) -> DateTimePrecision:
        return self.mDateTimePrecision

    def setDateTimePrecision(self, mode: DateTimePrecision):
        """
        Sets the precision with which the parsed DateTime information will be handled.
        :param mode: TimeSeriesViewer:DateTimePrecision
        :return:
        """
        if not isinstance(mode, DateTimePrecision):
            raise TypeError(f'Expected mode to be DateTimePrecision, got {type(mode).__name__}')
        # all_sources = list(self.mTSS.values())
        self.beginResetModel()
        self._clear()
        self.mDateTimePrecision = mode
        self.endResetModel()
        # self.beginResetModel()
        # self.addSources(all_sources)
        # self.endResetModel()
        # do we like to update existing sources?

    def setSensorMatching(self, flags: SensorMatching):
        """
        Sets the mode under which two source images can be considered as to be from the same sensor/product
        :param flags:
        :return:
        """
        if not isinstance(flags, SensorMatching):
            raise TypeError(f'Expected flags to be SensorMatching, got {type(flags).__name__}')
        if not bool(flags & SensorMatching.PX_DIMS):
            raise AssertionError('SensorMatching flags PX_DIMS needs to be set')
        if self.mSensorMatchingFlags != flags:
            self.mSensorMatchingFlags = flags
            self.mSensorCache.clear()

    def sourceUris(self) -> List[str]:
        """
        Returns the uris of all sources
        :return: [list-of-str]
        """
        uris = []
        for tsd in self:
            if not isinstance(tsd, TimeSeriesDate):
                raise TypeError(f'Expected tsd to be TimeSeriesDate, got {type(tsd).__name__}')
            uris.extend(tsd.sourceUris())
        return uris

    def __len__(self) -> int:
        return len(self.mTSDs)

    def __iter__(self) -> Iterator[TimeSeriesDate]:
        return iter(self.tsds())

    def __getitem__(self, slice):
        return self._dateRows[slice]

    # def __delitem__(self, slice):
    #    self.removeTSDs(slice)

    def __contains__(self, item):
        return item in self.mTSDs.items()

    def __repr__(self):
        info = ['TimeSeries:',
                f'\t{len(self.mTSS)} Images',
                f'\t{len(self)} Observation dates']
        return '\n'.join(info)

    def headerData(self, section, orientation, role):
        if not isinstance(section, int):
            raise TypeError(f'Expected section to be int, got {type(section).__name__}')

        if orientation == Qt.Orientation.Horizontal:
            if role == Qt.ItemDataRole.DisplayRole:
                return self.mColumnNames.get(section, str(section))
            if role == Qt.ItemDataRole.ToolTipRole:
                return self.mColumnToolTip.get(section, str(section))
        return None

    def parent(self, index: QModelIndex) -> QModelIndex:
        """
        Returns the parent index of a QModelIndex `index`
        :param index: QModelIndex
        :return: QModelIndex
        """
        if not index.isValid():
            return QModelIndex()

        node = index.internalPointer()
        if isinstance(node, TimeSeriesSource):
            date = self.mTSS2TSD.get(node.source())
            if date is not None:
                return self.tsdToIdx(date)
        return self.mRootIndex

    def rowCount(self, index: QModelIndex = None) -> int:
        """
        Return the row-count, i.e. number of child node for a TreeNode as index `index`.
        :param index: QModelIndex
        :return: int
        """
        if index is None:
            index = QModelIndex()

        if not index.isValid():
            return len(self)

        node = index.internalPointer()
        if index.column() == 0 and isinstance(node, TimeSeriesDate):
            return len(node)
        return 0

    def columnCount(self, index: QModelIndex = None) -> int:
        """
        Returns the number of columns
        :param index: QModelIndex
        :return:
        """

        return len(self.mColumnNames)

    def connectTreeView(self, treeView):
        self.mTreeView = treeView

    def index(self, row: int, column: int, parent: QModelIndex = None) -> QModelIndex:
        """
        Returns the QModelIndex
        :param row: int
        :param column: int
        :param parent: QModelIndex
        :return: QModelIndex
        """

        if parent is None:
            parent = self.mRootIndex
        else:
            if not isinstance(parent, QModelIndex):
                raise TypeError(f'Expected parent to be QModelIndex, got {type(parent).__name__}')

        if not self.hasIndex(row, column, parent):
            return QModelIndex()
        if parent == self.mRootIndex:
            return self.createIndex(row, column, self[row])

        return self.createIndex(row, column, parent.internalPointer()[row])

    def tsdToIdx(self, tsd: TimeSeriesDate) -> QModelIndex:
        """
        Returns an QModelIndex pointing on a TimeSeriesDate of interest
        :param tsd: TimeSeriesDate
        :return: QModelIndex
        """
        if tsd.mTimeSeries is self and 0 <= tsd.mRow < len(self) and self[tsd.mRow] is tsd:
            return self.createIndex(tsd.mRow, 0, tsd)
        return QModelIndex()

    def tsdFromIdx(self, index: QModelIndex) -> Optional[TimeSeriesDate]:
        """
        Returns the TimeSeriesDate related to an QModelIndex `index`.
        :param index: QModelIndex
        :return: TreeNode
        """

        if index.row() == -1 and index.column() == -1:
            return None
        elif not index.isValid():
            return None
        else:
            node = index.internalPointer()
            if isinstance(node, TimeSeriesDate):
                return node
            elif isinstance(node, TimeSeriesSource):
                return node.timeSeriesDate()

        return None

    def visibleTSDs(self) -> List[TimeSeriesDate]:
        """
        Returns the visible TSDs (which have TimeSeriesSource to be shown)
        :return:
        :rtype:
        """

        return sorted([tsd for tsd in self.tsds() if not tsd.checkState() == Qt.CheckState.Unchecked])

    def asMap(self) -> dict:

        results = {}
        sources = []
        sensors = {}
        for tss in self.sources():
            d = tss.asMap()
            sid = tss.sid()
            d[TimeSeriesSource.MKeySensor] = sensors.setdefault(sid, len(sensors))
            sources.append(d)

        results['sensors'] = {i: sid if isinstance(sid, dict) else json.loads(sid)
                              for sid, i in sensors.items()}
        results['sources'] = sources
        return results

    def fromMap(self,
                data: dict, feedback: QgsProcessingFeedback = QgsProcessingFeedback(),
                clear: bool = True):

        multistep = QgsProcessingMultiStepFeedback(4, feedback)
        multistep.setCurrentStep(1)
        multistep.setProgressText('Clean')
        if clear:
            self.clear()

        uri_vis = dict()

        multistep.setCurrentStep(2)
        multistep.setProgressText('Read Sources')
        sources = []

        SENSORS = data.get('sensors', {})
        # make the '0' json key an integer
        SENSORS = {int(k): SensorInstrument.fromMap(v) for k, v in SENSORS.items()}
        for sensor in SENSORS.values():
            self.addSensors(sensor)

        errors = set()

        context = SourceLoadingContext(QgsProject.instance().transformContext())
        for d in data.get('sources', []):
            sid = d.get(TimeSeriesSource.MKeySensor)
            if isinstance(sid, int):
                sensor = SENSORS.get(sid)
                if isinstance(sensor, SensorInstrument):
                    sid = sensor.id()
            elif isinstance(sid, dict):
                sid = sensorIDfromMap(sid)
            else:
                sid = None

            tss = None
            try:
                tss = TimeSeriesSource.fromMap(d, sid=sid, context=context)
                # s = ""
            except Exception as ex1:
                errors.add(str(ex1))

            if tss is None:
                try:
                    if src := d.get('source'):
                        tss = TimeSeriesSource.create(src)
                        tss.setIsVisible(d.get('visible', True))
                except Exception as ex2:
                    errors.add(str(ex2))

            if isinstance(tss, TimeSeriesSource):
                sources.append(tss)
            else:
                feedback.reportError(f'Unable to open source: {d}')
        if len(errors) > 0:
            msg = 'The following error(s) occurred one or multiple times when loading sources:'
            for err in errors:
                msg += f'\n\t{err}'
            feedback.reportError(msg)
        multistep.setCurrentStep(3)
        multistep.setProgressText('Add Sources')

        if len(sources) > 0:
            self.addSources(sources)

        for tss in self.sources():
            tss.setIsVisible(uri_vis.get(tss.source(), tss.isVisible()))

    def data(self, index: QModelIndex, role: Qt.ItemDataRole.DisplayRole):
        """
        :param index: QModelIndex
        :param role: Qt.ItemRole
        :return: object
        """
        if not isinstance(index, QModelIndex):
            raise TypeError(f'Expected index to be QModelIndex, got {type(index).__name__}')
        if not index.isValid():
            return None

        node = index.internalPointer()
        tsd = None
        tss = None
        if isinstance(node, TimeSeriesSource):
            tsd = node.timeSeriesDate()
            tss = node
        elif isinstance(node, TimeSeriesDate):
            tsd = node

        if tsd is None and tss is None:
            return None

        if role == Qt.ItemDataRole.UserRole:
            return node

        c = index.column()

        if isinstance(node, TimeSeriesSource):
            if role == Qt.ItemDataRole.DisplayRole:
                if c == self.cDate:
                    dateStr = tss.dtg().toString(Qt.DateFormat.ISODate)
                    if role == Qt.ItemDataRole.DisplayRole:
                        return ImageDateUtils.shortISODateString(dateStr)
                    else:
                        return dateStr
                if c == self.cImages:
                    return tss.source()
                if c == self.cNB:
                    return tss.nb()
                if c == self.cNL:
                    return tss.nl()
                if c == self.cNS:
                    return tss.ns()
                if c == self.cCRS:
                    return tss.crs().description()
                if c == self.cSensor:
                    return tsd.sensor().name()

            if role == Qt.ItemDataRole.ToolTipRole:
                tt = []

                if c == self.cDate:
                    dateStr = tss.dtg().toString(Qt.DateFormat.ISODate)
                    if role == Qt.ItemDataRole.DisplayRole:
                        dateStr = ImageDateUtils.shortISODateString(dateStr)
                    tt.append(dateStr)
                if c == self.cCRS:
                    tt.append(tss.crs().description())
                else:
                    tt.append(self.data(index, role=Qt.ItemDataRole.DisplayRole))
                if tss.isMissing():
                    tt.append(f'<span style="color:red">Cannot open: "{tss.source()}"</span>')
                return '<br>'.join([str(t) for t in tt])

            if role == Qt.ItemDataRole.CheckStateRole and c == 0:
                return Qt.CheckState.Checked if node.isVisible() else Qt.CheckState.Unchecked

            if role == Qt.ItemDataRole.DecorationRole and c == 0:
                return None

            if role == Qt.ItemDataRole.BackgroundRole and tsd in self.mVisibleDates:
                return QColor('yellow')

            if role == Qt.ItemDataRole.ForegroundRole and tss.isMissing():
                return QColor('red')

        if isinstance(node, TimeSeriesDate):
            if role in [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole]:
                if c == self.cSensor:
                    return tsd.sensor().name()
                if c == self.cImages:
                    return len(tsd)
                if c == self.cDate:
                    return ImageDateUtils.dateString(tsd.dtg(), self.dateTimePrecision())

            if role == Qt.ItemDataRole.CheckStateRole and index.column() == 0:
                return node.checkState()

            if role == Qt.ItemDataRole.BackgroundRole and tsd in self.mVisibleDates:
                return QColor('yellow')

        return None

    def dateRangeString(self, dateTimeRange: QgsDateTimeRange):

        return dateTimeRange.begin().toString(Qt.DateFormat.ISODate)

    def setData(self, index: QModelIndex, value: Any, role: int):

        if not index.isValid():
            return False

        result = False
        bVisibilityChanged = False
        node = index.internalPointer()
        if isinstance(node, TimeSeriesDate):
            if role == Qt.ItemDataRole.CheckStateRole and index.column() == 0:
                # update all TSS
                tssVisible = value == Qt.CheckState.Checked

                n = len(node)
                if n > 0:
                    for tss in node:
                        tss.setIsVisible(tssVisible)
                    self.dataChanged.emit(self.index(0, 0, index),
                                          self.index(self.rowCount(index) - 1, 0, index),
                                          [role])

                result = bVisibilityChanged = True

        if isinstance(node, TimeSeriesSource):
            if role == Qt.ItemDataRole.CheckStateRole and index.column() == 0:
                b = node.isVisible()
                node.setIsVisible(value == Qt.CheckState.Checked)
                result = bVisibilityChanged = b != node.isVisible()

                if bVisibilityChanged:
                    # update parent TSD node
                    self.dataChanged.emit(index.parent(), index.parent(), [role])

        if result:
            self.dataChanged.emit(index, index, [role])

        if bVisibilityChanged:
            self.sigVisibilityChanged.emit()

        return result

    def findSource(self, tss: TimeSeriesSource) -> TimeSeriesSource:
        """
        Returns the first TimeSeriesSource instance that is equal to the TimeSeriesSource.
        """
        for tsd in self:
            for tssCandidate in tsd:
                if tssCandidate == tss:
                    return tssCandidate
        return None

    def findDate(
        self,
        date: Union[
            str, QDateTime, datetime.datetime, TimeSeriesDate, TimeSeriesSource
        ]
    ) -> Optional[TimeSeriesDate]:
        """
        Returns the TimeSeriesDate closest to the date input argument
        :param date: QDateTime | str | TimeSeriesDate | datetime.datetime
        :return: TimeSeriesDate
        """
        if len(self) == 0:
            return None
        tsds = sorted(self.mTSDs.values())
        i = findNearestDateIndex(date, tsds)
        return tsds[i]

    def flags(self, index):
        if not isinstance(index, QModelIndex):
            raise TypeError(f'Expected index to be QModelIndex, got {type(index).__name__}')
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags

        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.column() == 0:
            flags = flags | Qt.ItemFlag.ItemIsUserCheckable
        return flags


def getSpatialPropertiesFromDataset(ds):
    if not isinstance(ds, gdal.Dataset):
        raise TypeError(f'Expected ds to be gdal.Dataset, got {type(ds).__name__}')

    nb = ds.RasterCount
    nl = ds.RasterYSize
    ns = ds.RasterXSize
    proj = ds.GetGeoTransform()
    px_x = float(abs(proj[1]))
    px_y = float(abs(proj[5]))

    crs = QgsCoordinateReferenceSystem(ds.GetProjection())

    return nb, nl, ns, crs, px_x, px_y


def extractWavelengthsFromGDALMetaData(ds: gdal.Dataset) -> (list, str):
    """
    Reads the wavelength info from standard metadata strings
    :param ds: gdal.Dataset
    :return: (list, str)
    """

    regWLkey = re.compile('^(center )?wavelength[_ ]*$', re.I)
    regWLUkey = re.compile('^wavelength[_ ]*units?$', re.I)
    regNumeric = re.compile(r"([-+]?\d*\.\d+|[-+]?\d+)", re.I)

    def findKey(d: dict, regex) -> str:
        for key in d.keys():
            if regex.search(key):
                return key

    # 1. try band level
    wlu = []
    wl = []
    for b in range(ds.RasterCount):
        band = ds.GetRasterBand(b + 1)
        if not isinstance(band, gdal.Band):
            raise TypeError(f'Expected band to be gdal.Band, got {type(band).__name__}')
        domains = band.GetMetadataDomainList()
        if not isinstance(domains, list):
            continue
        for domain in domains:
            md = band.GetMetadata_Dict(domain)

            keyWLU = findKey(md, regWLUkey)
            keyWL = findKey(md, regWLkey)

            if isinstance(keyWL, str) and isinstance(keyWLU, str):

                valueWL = float(md[keyWL])
                valueWLU = str(md[keyWLU]).lower()

                if valueWL > 0:
                    wl.append(valueWL)

                if valueWLU in LUT_WAVELENGTH_UNITS.keys():
                    wlu.append(LUT_WAVELENGTH_UNITS[valueWLU])

                break

    if len(wlu) == len(wl) and len(wl) == ds.RasterCount:
        return wl, wlu[0]

    # 2. try data set level
    for domain in ds.GetMetadataDomainList():
        md = ds.GetMetadata_Dict(domain)

        keyWLU = findKey(md, regWLUkey)
        keyWL = findKey(md, regWLkey)

        if isinstance(keyWL, str) and isinstance(keyWLU, str):

            wlu = LUT_WAVELENGTH_UNITS[md[keyWLU].lower()]
            matches = regNumeric.findall(md[keyWL])
            wl = [float(n) for n in matches]

            if len(wl) == ds.RasterCount:
                return wl, wlu

    return None, None


def extractWavelengthsFromRapidEyeXML(ds: gdal.Dataset, dom: QDomDocument) -> (list, str):
    nodes = dom.elementsByTagName('re:bandSpecificMetadata')
    # see http://schemas.rapideye.de/products/re/4.0/RapidEye_ProductMetadata_GeocorrectedLevel.xsd
    # wavelength and units not given in the XML
    # -> use values from https://www.satimagingcorp.com/satellite-sensors/other-satellite-sensors/rapideye/
    if nodes.count() == ds.RasterCount and ds.RasterCount == 5:
        wlu = r'nm'
        wl = [0.5 * (440 + 510),
              0.5 * (520 + 590),
              0.5 * (630 + 685),
              0.5 * (760 + 850),
              0.5 * (760 + 850)
              ]
        return wl, wlu
    return None, None


def extractWavelengthsFromDIMAPXML(ds: gdal.Dataset, dom: QDomDocument) -> (list, str):
    """
    :param dom: QDomDocument | gdal.Dataset
    :return: (list of wavelengths, str wavelength unit)
    """
    # DIMAP XML metadata?
    if not isinstance(dom, QDomDocument):
        raise TypeError(f'Expected dom to be QDomDocument, got {type(dom).__name__}')
    nodes = dom.elementsByTagName('Band_Spectral_Range')
    if nodes.count() > 0:
        candidates = []
        for element in [nodes.item(i).toElement() for i in range(nodes.count())]:
            _band = element.firstChildElement('BAND_ID').text()
            _wlu = element.firstChildElement('MEASURE_UNIT').text()
            wlMin = float(element.firstChildElement('MIN').text())
            wlMax = float(element.firstChildElement('MAX').text())
            _wl = 0.5 * wlMin + wlMax
            candidates.append((_band, _wl, _wlu))

        if len(candidates) == ds.RasterCount:
            candidates = sorted(candidates, key=lambda t: t[0])

            wlu = candidates[0][2]
            wlu = LUT_WAVELENGTH_UNITS[wlu]
            wl = [c[1] for c in candidates]
            return wl, wlu
    return None, None


def extractWavelengths(ds):
    """
    Returns the wavelength and wavelength units
    :param ds: gdal.Dataset
    :return: (float [list-of-wavelengths], str with wavelength unit)
    """

    if isinstance(ds, QgsRasterLayer):

        if ds.dataProvider().name() == 'gdal':
            uri = ds.source()
            return extractWavelengths(gdal.Open(uri))
        else:

            md = [line.split('=') for line in str(ds.metadata()).splitlines() if 'wavelength' in line.lower()]

            wl = wlu = None
            for kv in md:
                key, value = kv
                key = key.lower()
                value = value.strip()

                if key == 'wavelength':
                    tmp = re.findall(r'\d*\.\d+|\d+', value)  # find floats
                    if len(tmp) == 0:
                        tmp = re.findall(r'\d+', value)  # find integers
                    if len(tmp) == ds.bandCount():
                        wl = [float(w) for w in tmp]

                if key == 'wavelength units':
                    wlu = value
                    if wlu in LUT_WAVELENGTH_UNITS.keys():
                        wlu = LUT_WAVELENGTH_UNITS[wlu]

                if isinstance(wl, list) and isinstance(wlu, str):
                    return wl, wlu

    elif isinstance(ds, gdal.Dataset):

        def testWavelLengthInfo(wl, wlu) -> bool:
            if not isinstance(wl, list) or len(wl) != ds.RasterCount:
                return False
            return isinstance(wlu, str) and wlu in LUT_WAVELENGTH_UNITS

        # try band-specific metadata
        wl, wlu = extractWavelengthsFromGDALMetaData(ds)
        if testWavelLengthInfo(wl, wlu):
            return wl, wlu

        # try internal locations with XML info
        # SPOT DIMAP
        if 'xml:dimap' in ds.GetMetadataDomainList():
            md = ds.GetMetadata_Dict('xml:dimap')
            for key in md.keys():
                dom = QDomDocument()
                dom.setContent(key + '=' + md[key])
                wl, wlu = extractWavelengthsFromDIMAPXML(ds, dom)
                if testWavelLengthInfo(wl, wlu):
                    return wl, wlu

        # try separate XML files
        xmlReaders = [extractWavelengthsFromDIMAPXML, extractWavelengthsFromRapidEyeXML]
        for path in ds.GetFileList():
            if re.search(r'\.xml$', path, re.I) and not re.search(r'\.aux.xml$', path, re.I):
                dom = QDomDocument()
                with open(path, encoding='utf-8') as f:
                    dom.setContent(f.read())

                if dom.hasChildNodes():
                    for xmlReader in xmlReaders:
                        wl, wlu = xmlReader(ds, dom)
                        if testWavelLengthInfo(wl, wlu):
                            return wl, wlu

    return None, None
