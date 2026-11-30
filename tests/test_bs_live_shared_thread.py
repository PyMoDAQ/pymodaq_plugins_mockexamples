"""A master camera and its photodiode slave share one thread: both must stream in live mode"""
import pytest
import qt_themes
from pytest import fixture
from qtpy import QtWidgets

pytest.importorskip('pymodaq_plugins_mock', reason='The mock instruments of PyMoDAQ are needed')

from pymodaq_utils.config import GlobalConfig
from pymodaq.control_modules.enums import DAQTypesEnum
from pymodaq.dashboard import create_load_dashboard


@fixture
def detectors(qtbot):
    config = GlobalConfig()
    qt_themes.set_theme(theme=config('gui', 'style', 'theme')[0], style=config('gui', 'style', 'style')[0])
    shared_ui, dashboard = create_load_dashboard(show_dashboard=False)
    qtbot.addWidget(shared_ui.parent)
    qtbot.addWidget(dashboard.tree)
    creator = dashboard.module_creator
    cam = creator.create_detector('Cam', DAQTypesEnum.DAQ2D)
    creator.set_detector_type(cam, DAQTypesEnum.DAQ2D, 'BSCamera')
    creator.add_detector(cam)
    cam.init_hardware_ui(True)
    qtbot.waitUntil(lambda: cam.initialized_state, timeout=10000)
    photo = creator.create_detector('Photo', DAQTypesEnum.DAQ0D)
    creator.set_detector_type(photo, DAQTypesEnum.DAQ0D, 'BSPhotodiode')
    creator.add_detector(photo)
    photo.controller_and_thread.is_master = False
    photo.controller_and_thread.controller = cam.controller_and_thread.controller
    photo.controller_and_thread.thread = cam.controller_and_thread.thread
    photo.init_hardware_ui(True)
    qtbot.waitUntil(lambda: photo.initialized_state, timeout=10000)
    yield cam, photo
    cam.stop_grab()
    photo.stop_grab()
    QtWidgets.QApplication.processEvents()
    photo.quit_fun()  # the slave first, then the master that owns the shared thread
    cam.quit_fun()
    QtWidgets.QApplication.processEvents()
    dashboard.quit_fun()


def test_live_grab_of_master_and_slave(detectors, qtbot):
    cam, photo = detectors
    counts = {'cam': 0, 'photo': 0}
    cam.grab_done_signal.connect(lambda d: counts.__setitem__('cam', counts['cam'] + 1))
    photo.grab_done_signal.connect(lambda d: counts.__setitem__('photo', counts['photo'] + 1))
    cam.grab()
    photo.grab()
    qtbot.waitUntil(lambda: counts['cam'] >= 3 and counts['photo'] >= 3, timeout=10000)
