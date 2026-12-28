import os
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from qgis.PyQt.QtCore import QDate
from qgis.core import QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsProject, QgsRasterLayer

from eotimeseriesviewer.force import FORCEUtils
from eotimeseriesviewer.forceinputs import find_tile_folders, FindFORCEProductsTask, FORCEProductImportDialog, \
    read_tileids, rx_FORCE_TILEFOLDER
from eotimeseriesviewer.main import EOTimeSeriesViewer
from eotimeseriesviewer.qgispluginsupport.qps.utils import file_search
from eotimeseriesviewer.tests import EOTSVTestCase, start_app

start_app()

FORCE_CUBE = Path(os.environ.get('FORCE_CUBE', '-'))


class TestFindFORCEProductsTask(EOTSVTestCase):

    def test_search_results(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            a = root / 'X0001_Y0002'
            b = root / 'X-003_Y0004'
            empty = root / 'X0005_Y0006'
            mosaic = root / 'mosaic'
            for folder in (a, b, empty, mosaic):
                folder.mkdir()

            first = a / '20240228_LEVEL2_SEN2A_BOA.tif'
            leap = a / '20240229_LEVEL2_SEN2A_BOA.tif'
            repeated = b / leap.name
            last = b / '20240301_LEVEL2_SEN2B_BOA.vrt'
            other = b / '20240229_LEVEL2_SEN2B_QAI.tif'
            vrt = mosaic / '20240229_LEVEL2_SEN2A_BOA.vrt'
            extras = [a / 'custom_BOA.tif', b / '20240229_LEVEL2_SEN2A_BOA.dat', b / 'custom_BOA.hdr']
            for path in [first, leap, repeated, last, other, vrt, *extras, root / leap.name,
                         empty / 'custom_BOA.tif.aux.xml', empty / 'custom_BOA.TIF']:
                path.touch()
            nested = empty / 'directory_BOA.tif'
            nested.mkdir()
            (nested / leap.name).touch()

            day = QDate(2024, 2, 29)
            cases = [
                (root, 'BOA', {}, [first, leap, repeated, last, *extras]),
                (root, 'BOA', dict(tile_ids=[b.name, b.name, empty.name]), [repeated, last, *extras[1:]]),
                (root, 'BOA', dict(dateMin=day), [leap, repeated, last]),
                (root, 'BOA', dict(dateMax=day), [first, leap, repeated]),
                (root, 'BOA', dict(dateMin=day, dateMax=day), [leap, repeated]),
                (root, 'QAI', dict(dateMin=day, tile_ids=[b.name]), [other]),
                (a, 'BOA', {}, [first, leap, extras[0]]),
                (a, 'BOA', dict(tile_ids=[b.name]), []),
                (empty, 'BOA', {}, []),
                (mosaic, 'BOA', dict(tile_ids=[a.name]), [vrt]),
            ]
            for path, product, options, expected in cases:
                with self.subTest(path=path, product=product, options=options):
                    task = FindFORCEProductsTask(product, path, **options)
                    messages = []
                    task.taskInfo.connect(messages.append)
                    self.assertTrue(task.run())
                    self.assertCountEqual(task.files(), expected)
                    tiles = {p.parent.name for p in expected if p.parent != mosaic}
                    self.assertEqual(task.mFileTiles, tiles)
                    self.assertEqual(task.progress(), 100)
                    summary = f'Found {len(expected)} "{product}" files'
                    if tiles:
                        summary += f' in {len(tiles)} tiles'
                    self.assertEqual(messages[-1], summary + '.')

    def test_product_search_order(self):
        products = ('BOA', 'TOA', 'QAI', 'AOD', 'DST', 'WVP', 'VZN', 'HOT')
        with TemporaryDirectory() as directory:
            tile = Path(directory) / 'X0001_Y0002'
            tile.mkdir()
            for product in products:
                for ext in ('vrt', 'tif', 'dat', 'hdr', 'txt'):
                    (tile / f'20240229_LEVEL2_SEN2A_{product}.{ext}').touch()

            for product in products:
                with self.subTest(product=product):
                    # Reference the original file_search pattern and traversal order.
                    pattern = re.compile(rf'.*_{product}\.(vrt|tif|dat|hdr)$')
                    expected = [Path(p) for p in file_search(tile, pattern)]
                    task = FindFORCEProductsTask(product, tile)
                    self.assertTrue(task.run())
                    self.assertEqual(task.files(), expected)

    def test_canceled_search(self):
        with TemporaryDirectory() as directory:
            task = FindFORCEProductsTask('BOA', directory)
            task.cancel()
            self.assertFalse(task.run())
            self.assertEqual(task.files(), [])


# @unittest.skip('#TEST')
@unittest.skipIf(not FORCE_CUBE.is_dir(), 'FORCE_CUBE undefined / not a directory')
class FORCEImportTestCases(EOTSVTestCase):

    def force_tiles(self, n_tiles_max: int = 3):

        tile_names = []

        with os.scandir(FORCE_CUBE) as scan:
            for e in scan:
                if rx_FORCE_TILEFOLDER.match(e.name):
                    tile_names.append(e.name)
                if len(tile_names) >= n_tiles_max:
                    break
        return sorted(tile_names)

    @unittest.skipIf(EOTSVTestCase.runsInCI(), 'Blocking dialog')
    def test_dialog(self):
        d = FORCEProductImportDialog()

        self.showGui(d)

    def test_read_tileids(self):
        tile_ids = self.force_tiles()
        # construct string with duplications and different separators
        seps = [' ', '\n\t']
        text = []
        for sep in seps:
            text.append(sep.join(tile_ids))
        text = ';'.join(text)
        self.assertEqual(read_tileids(text), tile_ids)

        tile_ids = ['X002_Y002', 'X0003_Y0004']
        test_dir = self.createTestOutputDirectory()
        path_whilelist = test_dir / 'whitelist.txt'
        with open(path_whilelist, 'w') as f:
            f.write('\n'.join(tile_ids))

        d = FORCEProductImportDialog()
        d.setTileIDs(path_whilelist)
        ids = d.tileIds()
        self.assertEqual(set(tile_ids), set(ids))

    def test_read_files(self):

        tile_ids = self.force_tiles()
        dateMin = QDate(2019, 1, 1)
        dateMax = QDate(2020, 1, 3)
        task = FindFORCEProductsTask('BOA', FORCE_CUBE,
                                     tile_ids=tile_ids,
                                     dateMin=dateMin, dateMax=dateMax)
        task.run()

        self.assertTrue(len(task.files()) > 0)
        for f in task.files():
            self.assertTrue(f.parent.name in tile_ids)
            self.assertTrue(f.name.endswith('.tif'))

    @unittest.skipIf(not (FORCE_CUBE.is_dir() and (FORCE_CUBE / 'mosaic').is_dir()), 'Missing FORCE_CUBE/mosaic folder')
    def test_read_mosaic_vrts(self):
        root = FORCE_CUBE / 'mosaic'
        self.assertTrue(root.is_dir())

        task = FindFORCEProductsTask('BOA', root)
        task.run()
        self.assertTrue(len(task.files()) > 0)
        for f in task.files():
            self.assertTrue(f.name.endswith('_BOA.vrt'))

    @unittest.skipIf(not FORCE_CUBE.is_dir(), 'Missing FORCE_CUBE')
    def test_find_tilefolders(self):
        root = FORCE_CUBE
        folders = find_tile_folders(root)
        for f in folders:
            self.assertIsInstance(f, Path)
            self.assertTrue(f.is_dir())
            self.assertTrue(rx_FORCE_TILEFOLDER.match(f.name))

    @unittest.skipIf(EOTSVTestCase.runsInCI(), 'Blocking dialogs')
    def test_data_loading(self):
        d = FORCEProductImportDialog()
        d.setRootFolder(FORCE_CUBE)
        d.setProductType('VZN')

        tile_id = self.force_tiles()[0]

        d.setTileIDs(f'{tile_id},  {tile_id}')

        tiles = d.tileIds()
        self.assertEqual(tiles, [tile_id])
        self.showGui(d)

    @unittest.skipIf(not FORCE_CUBE.is_dir(), 'Missing FORCE_CUBE')
    def test_find_products(self):
        task = FindFORCEProductsTask('BOA', FORCE_CUBE, n_tiles_max=3)
        task.run()

        self.assertTrue(len(task.files()) > 0)
        for f in task.files():
            self.assertIsInstance(f, Path)
            self.assertTrue(f.is_file())
            self.assertTrue(f.name.endswith('BOA.tif'))

    def get_example_tiledir(self) -> str:

        tiles = [d.name for d in FORCEUtils.tileDirs(FORCE_CUBE)]
        self.assertGreater(len(tiles), 0)
        if 'X0066_Y0058' in tiles:
            tile_id = 'X0066_Y0058'
        else:
            tile_id = tiles[0]
        return tile_id

    @unittest.skipIf(not FORCE_CUBE.is_dir(), 'Missing FORCE_CUBE')
    def test_load_eotsv(self):

        eotsv = EOTimeSeriesViewer()
        eotsv.ui.show()
        tile_id = self.get_example_tiledir()
        # eotsv.loadFORCEProducts(force_cube=FORCE_CUBE, tile_ids=tile_id)

        task = FindFORCEProductsTask('BOA', FORCE_CUBE, tile_ids=[tile_id])
        task.run()
        files = task.files()[0:10]

        eotsv.addTimeSeriesImages(files, loadAsync=False)
        from example import exampleProfiles
        from qgis.core import QgsVectorLayer
        lyrV = QgsVectorLayer(exampleProfiles.as_posix(), exampleProfiles.stem)
        eotsv.addMapLayers([lyrV])

        self.showGui(eotsv.ui)
        eotsv.close()
        QgsProject.instance().removeAllMapLayers()

    def test_crs_check(self):
        tile_id = self.get_example_tiledir()

        # p = QgsProject.instance()
        for path in FORCEUtils.productFiles(FORCE_CUBE / tile_id, 'BOA'):
            lyr = QgsRasterLayer(path.as_posix())

            crs = QgsCoordinateReferenceSystem('EPSG:4326')

            trans = QgsCoordinateTransform()
            trans.setSourceCrs(lyr.crs())
            trans.setDestinationCrs(crs)

            self.assertTrue(trans.isValid())

            ext2 = trans.transformBoundingBox(lyr.extent())
            self.assertTrue(ext2.isFinite())
            break


if __name__ == '__main__':
    unittest.main()
