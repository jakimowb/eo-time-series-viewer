from enum import IntEnum
from weakref import proxy

from qgis.PyQt import sip
from qgis.PyQt.QtCore import QSignalBlocker, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QUndoCommand
from qgis.PyQt.QtWidgets import (QCheckBox, QFormLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                                 QTabBar, QToolButton, QUndoView, QVBoxLayout, QWidget)
from qgis.core import (Qgis, QgsApplication, QgsFeatureRenderer, QgsMapLayer, QgsPalLayerSettings, QgsProject,
                       QgsRasterLayer, QgsStyle, QgsVectorLayer, QgsVectorLayerSimpleLabeling)
from qgis.gui import (QgsFieldExpressionWidget, QgsFontButton, QgsGui, QgsMapCanvas, QgsMapLayerComboBox,
                      QgsMapLayerConfigWidget, QgsMapLayerConfigWidgetContext, QgsMapLayerConfigWidgetFactory,
                      QgsMapLayerStyleManagerWidget, QgsPanelWidget, QgsPanelWidgetStack, QgsPanelWidgetWrapper,
                      QgsRasterBandComboBox, QgsRasterHistogramWidget, QgsRasterTransparencyWidget,
                      QgsRendererPropertiesDialog,
                      QgsRendererRasterPropertiesWidget, QgsSymbolWidgetContext)

from eotimeseriesviewer.qgispluginsupport import qps
from eotimeseriesviewer.qgispluginsupport.qps.layerconfigwidgets.rasterbands import RasterBandConfigWidget
from eotimeseriesviewer.sensors import SensorMockupDataProvider
from eotimeseriesviewer.utils import layerStyleString, setLayerStyleString

_Category = QgsMapLayer.StyleCategory
_CATEGORIES = _Category.Symbology | _Category.Rendering | _Category.Labeling


class _Page(IntEnum):
    Symbology = 0
    Labels = 1
    Transparency = 2
    Histogram = 3
    Styles = 4
    History = 5


class _StyleChange(QUndoCommand):
    """Keep styling history on the layer, independent of the lifetime of the dock."""

    def __init__(self, layer: QgsMapLayer, title: str, before: str, after: str):
        super().__init__(title)
        self.layer = proxy(layer)
        self.before = before
        self.after = after
        self.initial = True

    def undo(self):
        setLayerStyleString(self.layer, self.before, _CATEGORIES)

    def redo(self):
        # QUndoStack.push calls redo, but the native editor already applied this change.
        if not self.initial:
            setLayerStyleString(self.layer, self.after, _CATEGORIES)
        self.initial = False


class _Labels(QgsPanelWidget):
    """Edit single labels without replacing an existing rule-based configuration."""

    edited = pyqtSignal()

    def __init__(self, layer: QgsVectorLayer, canvas: QgsMapCanvas, parent: QWidget):
        super().__init__(parent)
        self.layer = layer
        layout = QFormLayout(self)
        self.enabledBox = QCheckBox(self.tr('Show labels'))
        self.enabledBox.setChecked(layer.labelsEnabled())
        self.enabledBox.toggled.connect(self.edited)
        layout.addRow(self.enabledBox)
        labeling = layer.labeling()
        if labeling is not None and not isinstance(labeling, QgsVectorLayerSimpleLabeling):
            layout.addRow(QLabel(self.tr('Edit labeling rules in Layer Properties.')))
            self.settings = None
            return

        self.settings = labeling.settings() if labeling else QgsPalLayerSettings()
        self.field = QgsFieldExpressionWidget()
        self.field.setLayer(layer)
        if self.settings.fieldName:
            self.field.setField(self.settings.fieldName)
        self.field.fieldChanged.connect(self.edited)
        self.formatButton = QgsFontButton()
        self.formatButton.setLayer(layer)
        self.formatButton.setMapCanvas(canvas)
        self.formatButton.setTextFormat(self.settings.format())
        self.formatButton.changed.connect(self.edited)
        layout.addRow(self.tr('Value'), self.field)
        layout.addRow(self.tr('Text'), self.formatButton)

    def apply(self):
        if self.settings is not None:
            name, expression, valid = self.field.currentField()
            if not valid and self.enabledBox.isChecked():
                return
            self.settings.fieldName = name
            self.settings.isExpression = expression
            self.settings.setFormat(self.formatButton.textFormat())
            self.layer.setLabeling(QgsVectorLayerSimpleLabeling(self.settings))
        self.layer.setLabelsEnabled(self.enabledBox.isChecked())


class LayerStylingWidget(QWidget):
    """Embed the QGIS style editors for a selected layer or a project's layers."""

    styleChanged = pyqtSignal(QgsMapLayer)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._project = None
        self._layer = None
        self._canvas = None
        self._fallbackCanvas = None
        self._registeredFactories: list[QgsMapLayerConfigWidgetFactory] = []
        self._factoryTabs: list[QgsMapLayerConfigWidgetFactory] = []
        self._editor = None
        self._applying = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self.apply)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        self.layerCombo = QgsMapLayerComboBox(self)
        self.layerCombo.setFilters(Qgis.LayerFilter.HasGeometry | Qgis.LayerFilter.RasterLayer)
        self.layerCombo.hide()
        self.layerCombo.currentIndexChanged.connect(self._selectionChanged)
        layout.addWidget(self.layerCombo)
        self.placeholder = QLabel(self.tr('Select a vector or raster layer to edit its style.'))
        self.placeholder.setWordWrap(True)
        self.placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.placeholder)

        self.settings = QWidget(self)
        layout.addWidget(self.settings)
        self.settings.hide()
        body = QVBoxLayout(self.settings)
        body.setContentsMargins(0, 0, 0, 0)
        self.layerName = QLabel()
        self.layerName.setTextFormat(Qt.TextFormat.PlainText)
        self.layerName.setWordWrap(True)
        body.addWidget(self.layerName)
        self.tabs = QTabBar()
        body.addWidget(self.tabs)
        for name, icon in [(self.tr('Symbology'), 'propertyicons/symbology.svg'),
                           (self.tr('Labels'), 'labelingSingle.svg'),
                           (self.tr('Transparency'), 'propertyicons/transparency.svg'),
                           (self.tr('Histogram'), 'propertyicons/histogram.svg'),
                           (self.tr('Styles'), 'propertyicons/stylepreset.svg'),
                           (self.tr('History'), 'mActionHistory.svg')]:
            index = self.tabs.addTab(QgsApplication.getThemeIcon(icon), '')
            self.tabs.setTabToolTip(index, name)
            self.tabs.setAccessibleTabName(index, name)
        self.tabs.setExpanding(False)
        self.tabs.currentChanged.connect(self._changePage)
        self.stack = QgsPanelWidgetStack()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.stack)
        body.addWidget(scroll, 1)
        footer = QHBoxLayout()
        body.addLayout(footer)
        self.undoButton = QToolButton()
        self.redoButton = QToolButton()
        for button, title, icon in [(self.undoButton, self.tr('Undo'), 'mActionUndo.svg'),
                                    (self.redoButton, self.tr('Redo'), 'mActionRedo.svg')]:
            button.setIcon(QgsApplication.getThemeIcon(icon))
            button.setToolTip(title)
            footer.addWidget(button)
        self.liveUpdate = QCheckBox(self.tr('Live update'))
        self.liveUpdate.setChecked(True)
        self.liveUpdate.toggled.connect(self._liveToggled)
        footer.addWidget(self.liveUpdate)
        footer.addStretch()
        self.applyButton = QPushButton(self.tr('Apply'))
        self.applyButton.clicked.connect(self.apply)
        footer.addWidget(self.applyButton)

    def project(self) -> QgsProject | None:
        return self._project

    def setProject(self, project: QgsProject | None):
        if project is not None and not isinstance(project, QgsProject):
            raise TypeError('Expected a QgsProject or None')
        if self._project is project:
            return
        if self._project is not None:
            self._project.destroyed.disconnect(self._projectDeleted)
        self._project = project
        self.layerCombo.setVisible(project is not None)
        self.layerName.setVisible(project is None)
        with QSignalBlocker(self.layerCombo):
            self.layerCombo.setProject(project if project is not None else QgsProject.instance())
            if project is not None:
                project.destroyed.connect(self._projectDeleted)
                if self._layer is not None and project.mapLayer(self._layer.id()) is self._layer:
                    self.layerCombo.setLayer(self._layer)
        if project is not None:
            self._selectionChanged()

    def _projectDeleted(self):
        self._project = None
        self.layerCombo.hide()
        self.layerName.show()

    def _selectionChanged(self):
        if self._project is not None:
            self.setMapLayer(self.layerCombo.currentLayer())

    def mapLayer(self) -> QgsMapLayer | None:
        return self._layer

    def registerMapLayerConfigWidgetFactory(self, factory: QgsMapLayerConfigWidgetFactory):
        """Register an additional styling page for this viewer only."""
        if not isinstance(factory, QgsMapLayerConfigWidgetFactory):
            raise TypeError('Expected a QgsMapLayerConfigWidgetFactory')
        if factory not in self._registeredFactories:
            self._registeredFactories.append(factory)
            self.refreshPageFactories()

    def unregisterMapLayerConfigWidgetFactory(self, factory: QgsMapLayerConfigWidgetFactory):
        if factory in self._registeredFactories:
            self._registeredFactories.remove(factory)
            self.refreshPageFactories()

    def refreshPageFactories(self):
        """Discover compatible pages without discarding edits on an unchanged page."""
        factories = {}
        if self._layer is not None:
            providers = QgsGui.providerGuiRegistry().mapLayerConfigWidgetFactories(self._layer)
            for factory in [*providers, *qps.mapLayerConfigWidgetFactories(), *self._registeredFactories]:
                if not sip.isdeleted(factory) and factory.supportsStyleDock() and factory.supportsLayer(self._layer):
                    factories.setdefault(factory.title(), factory)

        pages = list(factories.values())
        if pages == self._factoryTabs:
            return
        index = self.tabs.currentIndex()
        active = self._factoryTabs[index - len(_Page)] if index >= len(_Page) else None
        replacing_editor = active is not None and active not in pages and self._editor is not None
        if replacing_editor:
            self._finishLiveEdit()
        with QSignalBlocker(self.tabs):
            while self.tabs.count() > len(_Page):
                self.tabs.removeTab(self.tabs.count() - 1)
            self._factoryTabs = pages
            for title, factory in factories.items():
                icon = factory.icon()
                tab = self.tabs.addTab(icon, title if factory is active or icon.isNull() else '')
                self.tabs.setTabToolTip(tab, title)
                self.tabs.setAccessibleTabName(tab, title)
            if active is not None:
                index = len(_Page) + pages.index(active) if active in pages else _Page.Symbology
                self.tabs.setCurrentIndex(index)
        if replacing_editor:
            self._showPage()

    def setMapLayer(self, layer: QgsMapLayer | None, canvas: QgsMapCanvas | None = None):
        """Show the layer's editors, using the optional map canvas for extent and picking."""
        if layer is not None and not isinstance(layer, QgsMapLayer):
            raise TypeError('Expected a QgsMapLayer or None')
        if not isinstance(layer, (QgsVectorLayer, QgsRasterLayer)) or not layer.isValid() or not layer.isSpatial():
            layer = None
        if self._project is not None:
            with QSignalBlocker(self.layerCombo):
                self.layerCombo.setLayer(layer)
        canvasChanged = canvas is not self._canvas
        self._canvas = canvas
        if layer is self._layer:
            self.refreshPageFactories()
            if canvasChanged:
                self._finishLiveEdit()
                self._showPage()
            return
        self._finishLiveEdit()
        self._clearPage()
        if self._layer is not None and not sip.isdeleted(self._layer):
            self._layer.willBeDeleted.disconnect(self._layerDeleted)
            self._layer.styleChanged.disconnect(self._styleChanged)
            self._layer.nameChanged.disconnect(self._updateName)
            stack = self._layer.undoStackStyles()
            self.undoButton.clicked.disconnect(stack.undo)
            self.redoButton.clicked.disconnect(stack.redo)
            stack.canUndoChanged.disconnect(self.undoButton.setEnabled)
            stack.canRedoChanged.disconnect(self.redoButton.setEnabled)

        self._layer = layer
        self.placeholder.setVisible(layer is None)
        self.settings.setVisible(layer is not None)
        # Keep a compatible factory page open when a sensor resolves to a new date's raster.
        if self.tabs.currentIndex() < len(_Page):
            with QSignalBlocker(self.tabs):
                self.tabs.setCurrentIndex(_Page.Symbology)
        self.refreshPageFactories()
        if layer is None:
            return
        self._updateName()
        layer.nameChanged.connect(self._updateName)
        layer.willBeDeleted.connect(self._layerDeleted)
        layer.styleChanged.connect(self._styleChanged)
        stack = layer.undoStackStyles()
        self.undoButton.clicked.connect(stack.undo)
        self.redoButton.clicked.connect(stack.redo)
        stack.canUndoChanged.connect(self.undoButton.setEnabled)
        stack.canRedoChanged.connect(self.redoButton.setEnabled)
        self.undoButton.setEnabled(stack.canUndo())
        self.redoButton.setEnabled(stack.canRedo())
        raster = isinstance(layer, QgsRasterLayer)
        with QSignalBlocker(self.tabs):
            self.tabs.setTabVisible(_Page.Labels, not raster)
            self.tabs.setTabVisible(_Page.Transparency, raster)
            self.tabs.setTabVisible(_Page.Histogram, raster and bool(
                layer.dataProvider().capabilities() & Qgis.RasterInterfaceCapability.Size))
        self._showPage()

    def _updateName(self):
        self.layerName.setText(self._layer.name())

    def _layerDeleted(self):
        self._clearPage()
        self.setMapLayer(None)

    def _styleChanged(self):
        if not self._applying and self._editor is not None:
            self._showPage()

    def _finishLiveEdit(self):
        # The band editor delays its own change signal, sometimes beyond the next canvas refresh.
        pending_band = isinstance(self._editor, RasterBandConfigWidget) and self._editor.mChangedTimer.isActive()
        if self.liveUpdate.isChecked() and (self._timer.isActive() or pending_band) and not sip.isdeleted(self._layer):
            self.apply()

    def _changePage(self):
        self._finishLiveEdit()
        self._showPage()

    def _clearPage(self):
        self._timer.stop()
        self.stack.clear()
        self._editor = None

    def showEvent(self, event):
        super().showEvent(event)
        self.refreshPageFactories()
        if self.stack.mainPanel() is None:
            self._showPage()

    def _showPage(self):
        self._clearPage()
        layer = self._layer
        # Avoid constructing renderer widgets for every date when the dock is hidden.
        if layer is None or not self.isVisible():
            return
        canvas = self._canvas
        if canvas is None:
            # QgsRendererRasterPropertiesWidget needs a canvas for its min/max extent.
            if self._fallbackCanvas is None:
                self._fallbackCanvas = QgsMapCanvas(self)
                self._fallbackCanvas.hide()
            canvas = self._fallbackCanvas
            canvas.setDestinationCrs(layer.crs())
            canvas.setExtent(layer.extent())

        page = self.tabs.currentIndex()
        # Externally supplied spatial layers can also lack a renderer. The native
        # dialog clones it unconditionally when the user changes renderer type.
        if page == _Page.Symbology and isinstance(layer, QgsVectorLayer) and layer.renderer() is None:
            layer.setRenderer(QgsFeatureRenderer.defaultRenderer(layer.geometryType()))
        self._editorTitle = self.tabs.tabToolTip(page)
        for tab in range(self.tabs.count()):
            show_title = tab == page or self.tabs.tabIcon(tab).isNull()
            self.tabs.setTabText(tab, self.tabs.tabToolTip(tab) if show_title else '')
        editable = page not in (_Page.Styles, _Page.History)
        self.applyButton.setEnabled(editable)
        self.liveUpdate.setEnabled(editable)
        # Some raster renderer selectors modify the layer before apply() is called.
        if editable:
            self._savedStyle = layerStyleString(layer, _CATEGORIES)
        if page == _Page.Symbology and isinstance(layer, QgsVectorLayer):
            renderer = QgsRendererPropertiesDialog(layer, QgsStyle.defaultStyle(), True, self.stack)
            context = QgsSymbolWidgetContext()
            context.setMapCanvas(canvas)
            renderer.setContext(context)
            renderer.setDockMode(True)
            panel = QgsPanelWidgetWrapper(renderer, self.stack)
            renderer.showPanel.connect(panel.openPanel)
            renderer.widgetChanged.connect(self._edited)
            self._editor = renderer
        elif page == _Page.Labels:
            panel = _Labels(layer, canvas, self.stack)
            panel.edited.connect(self._edited)
            self._editor = panel
        elif page == _Page.Styles:
            panel = QgsMapLayerStyleManagerWidget(layer, canvas, self.stack)
        elif page == _Page.History:
            panel = QgsPanelWidgetWrapper(QUndoView(layer.undoStackStyles(), self.stack), self.stack)
        elif page >= len(_Page):
            factory = self._factoryTabs[page - len(_Page)]
            panel = factory.createWidget(layer, canvas, True, self.stack)
            if panel is None:
                self.applyButton.setEnabled(False)
                self.liveUpdate.setEnabled(False)
                return
            self._editor = panel
        else:
            if page == _Page.Transparency:
                panel = QgsRasterTransparencyWidget(layer, canvas, self.stack)
                self._editor = panel
            else:
                renderer = QgsRendererRasterPropertiesWidget(layer, canvas, self.stack)
                self._editor = renderer
                panel = renderer
                if page == _Page.Histogram:
                    panel = QgsRasterHistogramWidget(layer, self.stack)
                    renderer.setParent(panel)
                    renderer.hide()
                    panel.setRendererWidget(layer.renderer().type(), renderer.currentRenderWidget())
                    panel.setActive(True)
                    panel.widgetChanged.connect(self._edited)
        panel.setDockMode(True)
        if page >= len(_Page):
            context = QgsMapLayerConfigWidgetContext()
            context.setMapCanvas(canvas)
            panel.setMapLayerConfigWidgetContext(context)
            if isinstance(panel, RasterBandConfigWidget) and isinstance(layer.dataProvider(), SensorMockupDataProvider):
                # The first image can replace the sensor's initial style before the delayed change signal.
                for combo in panel.findChildren(QgsRasterBandComboBox):
                    combo.bandChanged.connect(self._proxyBandChanged)
        if isinstance(self._editor, QgsMapLayerConfigWidget):
            # QgsPanelWidget.widgetChanged was renamed in QGIS 4.4.
            signal = self._editor.changed if hasattr(self._editor, 'changed') else self._editor.widgetChanged
            signal.connect(self._edited)
        self.stack.setMainPanel(panel)

    def _proxyBandChanged(self):
        if self.liveUpdate.isChecked() and self._editor is not None and self._editor.isAncestorOf(self.sender()):
            self.apply()

    def _liveToggled(self, enabled: bool):
        if enabled:
            self._edited()
        else:
            self._timer.stop()

    def _edited(self):
        if not self._applying and self.liveUpdate.isChecked() and self._editor is not None:
            self._timer.start()

    def apply(self):
        self._timer.stop()
        layer = self._layer
        if layer is None or self._editor is None or self._applying:
            return
        self._applying = True
        try:
            self._editor.apply()
            after = layerStyleString(layer, _CATEGORIES)
            if self._savedStyle != after:
                # Raster transparency and color filters can change in place without
                # notifying the sensor's other canvases of the completed style.
                if isinstance(layer, QgsRasterLayer):
                    layer.emitStyleChanged()
                # SIP must keep the stack wrapper alive for Python undo/redo overrides.
                layer._eotsvStyleStack = layer.undoStackStyles()
                layer._eotsvStyleStack.push(_StyleChange(layer, self._editorTitle, self._savedStyle, after))
                self._savedStyle = after
                if not isinstance(self._editor, QgsMapLayerConfigWidget) or self._editor.shouldTriggerLayerRepaint():
                    layer.triggerRepaint()
                if layer.project() is not None:
                    layer.project().setDirty(True)
                self.styleChanged.emit(layer)
        finally:
            self._applying = False
