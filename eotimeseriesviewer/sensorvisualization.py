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
from typing import Optional

from qgis.PyQt.QtCore import QAbstractListModel, QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt
from qgis.PyQt.QtWidgets import QHeaderView
from qgis.gui import QgsDockWidget

from eotimeseriesviewer import DIR_UI
from eotimeseriesviewer.qgispluginsupport.qps.utils import loadUi
from eotimeseriesviewer.sensors import SensorInstrument
from eotimeseriesviewer.timeseries.source import TimeSeriesDate
from eotimeseriesviewer.timeseries.timeseries import TimeSeries


class SensorDockUI(QgsDockWidget):
    def __init__(self, parent=None):
        super(SensorDockUI, self).__init__(parent)
        loadUi(DIR_UI / 'sensordock.ui', self)

        self.TS = None
        self.mSensorModel: SensorTableModel = None
        self.mSortedModel: QSortFilterProxyModel = QSortFilterProxyModel()

    def setTimeSeries(self, timeSeries):
        if not isinstance(timeSeries, TimeSeries):
            raise TypeError(f'Expected timeSeries to be TimeSeries, got {type(timeSeries).__name__}')
        self.TS = timeSeries
        self.mSensorModel = SensorTableModel(self.TS)
        self.mSortedModel.setSourceModel(self.mSensorModel)
        self.sensorView.setModel(self.mSortedModel)
        self.sensorView.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)


class SensorTableModel(QAbstractTableModel):
    cName = 0
    cBands = 1
    cDates = 2
    cImages = 3
    cWL = 4
    cSID = 5

    def __init__(self, timeSeries: TimeSeries, parent=None, *args):

        super(SensorTableModel, self).__init__()
        if not isinstance(timeSeries, TimeSeries):
            raise TypeError(f'Expected timeSeries to be TimeSeries, got {type(timeSeries).__name__}')

        # define column names
        self.mColumNames = {
            self.cName: "Name",
            self.cBands: "Bands",
            self.cDates: "Dates",
            self.cImages: "Images",
            self.cWL: "Wavelengths",
            self.cSID: "Sensor ID"
        }

        self.TS = timeSeries

        self.TS.sigSensorAdded.connect(self.addSensor)
        self.TS.sigSensorRemoved.connect(self.removeSensor)
        self.TS.sigTimeSeriesDatesAdded.connect(self.onTimeSeriesSourceChanges)
        self.TS.sigTimeSeriesDatesRemoved.connect(self.onTimeSeriesSourceChanges)
        self.TS.dataChanged.connect(self.onDateDataChanged)
        self.mSensors = []
        for s in self.TS.sensors():
            self.addSensor(s)

    def onDateDataChanged(self, first: QModelIndex, last: QModelIndex, roles: list):
        # Source edits also notify their parent date. Ignore child rows and map highlighting.
        if first.parent().isValid() or (roles and Qt.ItemDataRole.CheckStateRole not in roles):
            return
        if first.row() == last.row() and first.isValid():
            self.updateSensor(first.internalPointer().sensor())
        elif self.mSensors:
            self.dataChanged.emit(self.index(0, self.cName), self.index(len(self.mSensors) - 1, self.cName),
                                  [Qt.ItemDataRole.CheckStateRole])

    def onTimeSeriesSourceChanges(self, timeSeriesDates: list):
        """
        Reaction on changes in the time series data sources
        :param timeSeriesDates: list
        """
        sensors = set()
        for tsd in timeSeriesDates:
            if not isinstance(tsd, TimeSeriesDate):
                raise TypeError(f'Expected tsd to be TimeSeriesDate, got {type(tsd).__name__}')
            sensors.add(tsd.sensor())

        for sensor in sensors:
            self.updateSensor(sensor)

    def addSensor(self, sensor: SensorInstrument):
        """
        Adds a sensor
        :param sensor: SensorInstrument
        """
        if not isinstance(sensor, SensorInstrument):
            raise TypeError(f'Expected sensor to be SensorInstrument, got {type(sensor).__name__}')
        if sensor in self.mSensors:
            return
        i = self.rowCount()
        self.beginInsertRows(QModelIndex(), i, i)
        self.mSensors.append(sensor)
        sensor.sigNameChanged.connect(lambda *args, s=sensor: self.updateSensor(s))
        self.endInsertRows()

    def updateSensor(self, sensor: SensorInstrument):
        if not isinstance(sensor, SensorInstrument):
            raise TypeError(f'Expected sensor to be SensorInstrument, got {type(sensor).__name__}')
        if sensor in self.mSensors:
            tl = self.getIndexFromSensor(sensor)
            br = self.index(tl.row(), self.columnCount() - 1)
            self.dataChanged.emit(tl, br)

    def removeSensor(self, sensor: SensorInstrument):
        """
        Removes a SensorInstrument
        :param sensor: SensorInstrument
        """
        if not isinstance(sensor, SensorInstrument):
            raise TypeError(f'Expected sensor to be SensorInstrument, got {type(sensor).__name__}')
        if sensor in self.mSensors:
            i = self.mSensors.index(sensor)
            self.beginRemoveRows(QModelIndex(), i, i)
            self.mSensors.remove(sensor)
            self.endRemoveRows()

    def rowCount(self, parent=QModelIndex()):
        return len(self.mSensors)

    def removeRows(self, row, count, parent=QModelIndex()):
        self.beginRemoveRows(parent, row, row + count - 1)
        toRemove = self.mSensors[row:row + count]
        for tsd in toRemove:
            self.mSensors.remove(tsd)
        self.endRemoveRows()

    def getIndexFromSensor(self, sensor) -> QModelIndex:
        return self.index(self.mSensors.index(sensor), self.cName)

    def getSensorFromIndex(self, index) -> Optional[SensorInstrument]:
        if index.isValid():
            return self.mSensors[index.row()]
        return None

    def columnCount(self, parent=QModelIndex()):
        return len(self.mColumNames)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if role is None or not index.isValid():
            return None

        value = None
        c = index.column()

        sensor = self.getSensorFromIndex(index)
        if not isinstance(sensor, SensorInstrument):
            raise TypeError(f'Expected sensor to be SensorInstrument, got {type(sensor).__name__}')

        if role in [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole]:

            if c == self.cName:
                value = sensor.name()

            elif c == self.cBands:
                value = str(sensor.nb)

            elif c == self.cImages:
                n = 0
                for tsd in self.TS.tsds(sensor=sensor):
                    if not isinstance(tsd, TimeSeriesDate):
                        raise TypeError(f'Expected tsd to be TimeSeriesDate, got {type(tsd).__name__}')
                    n += len(tsd.sources())
                value = n

            elif c == self.cDates:
                value = len(self.TS.tsds(sensor=sensor))

            elif c == self.cSID:
                value = sensor.id()

            elif c == self.cWL:
                if sensor.wl is None or len(sensor.wl) == 0:
                    value = 'undefined'
                else:
                    value = ','.join([str(w) for w in sensor.wl])
                    if sensor.wlu is not None:
                        value += '[{}]'.format(sensor.wlu)

        elif role == Qt.ItemDataRole.CheckStateRole and c == self.cName:
            visible = (source.isVisible() for date in self.TS.tsds(sensor=sensor) for source in date)
            first = next(visible, None)
            if first is None:
                return None
            if any(state != first for state in visible):
                return Qt.CheckState.PartiallyChecked
            return Qt.CheckState.Checked if first else Qt.CheckState.Unchecked

        elif role == Qt.ItemDataRole.ToolTipRole and c == self.cName:
            return self.tr('Show or hide all dates for this sensor. Double-click the name to rename it.')

        elif role == Qt.ItemDataRole.UserRole:
            value = sensor

        return value

    def setData(self, index, value, role=None):
        if role is None or not index.isValid():
            return False

        c = index.column()

        sensor = self.getSensorFromIndex(index)
        if not isinstance(sensor, SensorInstrument):
            raise TypeError(f'Expected sensor to be SensorInstrument, got {type(sensor).__name__}')
        if role == Qt.ItemDataRole.CheckStateRole and c == self.cName:
            try:
                state = Qt.CheckState(value)
            except (TypeError, ValueError):
                return False
            dates = self.TS.tsds(sensor=sensor)
            if state == Qt.CheckState.PartiallyChecked or not dates:
                return False
            self.TS.setSourceVisibility(dates, state == Qt.CheckState.Checked)
            return True

        b = False
        if role == Qt.ItemDataRole.EditRole and c == self.cName:
            if len(value) == 0:  # do not accept empty strings
                b = False
            else:
                sensor.setName(str(value))
                b = True

        # data changed will be emitted via signal from sensor in updateSensor

        return b

    def index(self, row: int, col: int, parent: QModelIndex = None):
        return self.createIndex(row, col, self.mSensors[row])

    def flags(self, index):
        if index.isValid():
            flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
            if index.column() in [self.cName]:  # allow check state
                flags = flags | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEditable
            return flags
            # return item.qt_flags(index.column())
        return None

    def headerData(self, col, orientation, role):
        if Qt is None:
            return None
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.mColumNames[col]
        elif orientation == Qt.Orientation.Vertical and role == Qt.ItemDataRole.DisplayRole:
            return col + 1
        return None


class SensorListModel(QAbstractListModel):

    def __init__(self, timeSeries: TimeSeries, parent=None, *args):

        super(SensorListModel, self).__init__()
        if not isinstance(timeSeries, TimeSeries):
            raise TypeError(f'Expected timeSeries to be TimeSeries, got {type(timeSeries).__name__}')
        self.TS = timeSeries
        self.TS.sigSensorAdded.connect(self.insertSensor)
        self.TS.sigSensorRemoved.connect(self.removeSensor)

        self.mSensors = []
        self.sortColumnIndex = 0
        self.sortOrder = Qt.SortOrder.AscendingOrder
        for s in self.TS.sensors():
            self.insertSensor(s)

    def insertSensor(self, sensor, i=None):
        if not isinstance(sensor, SensorInstrument):
            raise TypeError(f'Expected sensor to be SensorInstrument, got {type(sensor).__name__}')
        if i is None:
            i = len(self.mSensors)
            self.beginInsertRows(QModelIndex(), i, i)
            self.mSensors.insert(i, sensor)
            self.endInsertRows()

    def removeSensor(self, sensor):
        if not isinstance(sensor, SensorInstrument):
            raise TypeError(f'Expected sensor to be SensorInstrument, got {type(sensor).__name__}')
        if sensor in self.mSensors:
            i = self.mSensors.index(sensor)
            self.beginRemoveRows(QModelIndex(), i, i)
            self.mSensors.remove(sensor)
            self.endRemoveRows()

    def sort(self, col, order):
        if self.rowCount() == 0:
            return

        self.layoutAboutToBeChanged.emit()
        r = order != Qt.SortOrder.AscendingOrder
        self.mSensors.sort(key=lambda s: s.name(), reverse=r)
        self.layoutChanged.emit()

    def rowCount(self, parent=QModelIndex()):
        return len(self.mSensors)

    def removeRows(self, row, count, parent=QModelIndex()):
        self.beginRemoveRows(parent, row, row + count - 1)
        toRemove = self.mSensors[row:row + count]
        for tsd in toRemove:
            self.mSensors.remove(tsd)
        self.endRemoveRows()

    def sensor2idx(self, sensor):
        if not isinstance(sensor, SensorInstrument):
            raise TypeError(f'Expected sensor to be SensorInstrument, got {type(sensor).__name__}')
        return self.createIndex(self.mSensors.index(sensor), 0)

    def idx2sensor(self, index):
        if not isinstance(index, QModelIndex):
            raise TypeError(f'Expected index to be QModelIndex, got {type(index).__name__}')
        if index.isValid():
            return self.mSensors[index.row()]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if role is None or not index.isValid():
            return None

        value = None
        sensor = self.idx2sensor(index)
        if not isinstance(sensor, SensorInstrument):
            raise TypeError(f'Expected sensor to be SensorInstrument, got {type(sensor).__name__}')

        if role == Qt.ItemDataRole.DisplayRole:
            value = sensor.name()
        elif role == Qt.ItemDataRole.UserRole:
            value = sensor
        return value

    def flags(self, index):
        if index.isValid():
            flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
            return flags
            # return item.qt_flags(index.column())
        return None

    def headerData(self, col, orientation, role):
        if Qt is None:
            return None
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.columnames[col]
        elif orientation == Qt.Orientation.Vertical and role == Qt.ItemDataRole.DisplayRole:
            return col
        return None
