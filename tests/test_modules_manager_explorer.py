"""Tests of the teaching extension exploring the ModulesManager (asynchronous and blocking calls)"""
import time

import pytest
import qt_themes
from pytest import fixture
from qtpy import QtCore, QtWidgets

pytest.importorskip('pymodaq_plugins_mock', reason='The mock instruments of PyMoDAQ are needed')

from pymodaq_utils.config import GlobalConfig

from pymodaq.control_modules.enums import DAQTypesEnum
from pymodaq.dashboard import create_load_dashboard
from pymodaq.utils.custom_ext import CustomExt
from pymodaq.utils.gui_utils.loader_utils import create_extension

from pymodaq_plugins_mockexamples.extensions import modules_manager_explorer
from pymodaq_plugins_mockexamples.extensions.modules_manager_explorer import ModulesManagerExplorer

ASYNC = 'asynchronous (callback)'


def test_is_a_dashboard_extension():
    assert modules_manager_explorer.EXTENSION_NAME
    assert modules_manager_explorer.CLASS_NAME == ModulesManagerExplorer.__name__
    assert issubclass(ModulesManagerExplorer, CustomExt)


@fixture
def extension(qtbot):
    """The extension, in a Dashboard with an initialized mock actuator, a mock 0D detector and a mock 1D detector"""
    config = GlobalConfig()
    qt_themes.set_theme(theme=config('gui', 'style', 'theme')[0], style=config('gui', 'style', 'style')[0])
    shared_ui, dashboard = create_load_dashboard(show_dashboard=False)
    qtbot.addWidget(shared_ui.parent)
    qtbot.addWidget(dashboard.tree)

    creator = dashboard.module_creator
    actuator = creator.create_actuator('Move', 'Mock', None)
    creator.set_actuator_type(actuator, 'Mock')
    creator.add_actuator(actuator)
    detectors = []
    for title, dim in (('Det0D', DAQTypesEnum.DAQ0D), ('Det1D', DAQTypesEnum.DAQ1D)):
        detector = creator.create_detector(title, dim)
        creator.set_detector_type(detector, dim, 'Mock')
        creator.add_detector(detector)
        detectors.append(detector)
    modules = [actuator, *detectors]
    for module in modules:
        module.init_hardware_ui(True)
    qtbot.waitUntil(lambda: all(module.initialized_state for module in modules), timeout=10000)
    dashboard.modules_manager.actuators_all = [actuator]
    dashboard.modules_manager.detectors_all = detectors

    win_ext, ext = create_extension(dashboard, ModulesManagerExplorer, show_extension=False)
    ext.do_things_after_experiment_set('mock experiment', False)
    yield ext, actuator
    ext.quit_fun()
    QtWidgets.QApplication.processEvents()
    dashboard.quit_fun()


def select_all(ext):
    ext.modules_manager.selected_detectors_name = ['Det0D', 'Det1D']
    ext.modules_manager.selected_actuators_name = ['Move']


def test_lists_the_modules_and_logs_the_selection(extension):
    ext, _ = extension
    assert ext.modules_manager.detectors_name == ['Det0D', 'Det1D']
    assert ext.modules_manager.actuators_name == ['Move']
    assert ext.modules_manager.selected_detectors_name == []  # nothing is selected at first
    assert modules_manager_explorer.EXPERIMENT_FILE.is_file()  # the log tells where the optional experiment is
    assert str(modules_manager_explorer.EXPERIMENT_FILE) in ext.log_widget.toPlainText()
    select_all(ext)
    log = ext.log_widget.toPlainText()
    assert 'detectors_changed' in log and 'actuators_changed' in log


def test_asynchronous_grab_shows_the_data_of_the_callback(extension, qtbot):
    ext, _ = extension
    select_all(ext)
    ext.grab()
    assert ext._busy  # the call returned before the data were here
    qtbot.waitUntil(lambda: not ext._busy, timeout=15000)
    assert len(ext.dispatcher.viewers) == 2  # one viewer per data: 0D and 1D
    assert 'callback of the grab' in ext.log_widget.toPlainText()


def test_asynchronous_move(extension, qtbot):
    ext, actuator = extension
    ext.modules_manager.selected_actuators_name = ['Move']
    ext.settings['move', 'position'] = 3.
    ext.move()
    qtbot.waitUntil(lambda: 'callback of the move' in ext.log_widget.toPlainText(), timeout=15000)


def test_blocking_calls_connect_the_modules_temporarily(extension, qtbot):
    ext, _ = extension
    select_all(ext)
    ext.settings['mode'] = 'blocking'
    assert not ext.modules_manager.detectors_connected
    ext.grab()
    log = ext.log_widget.toPlainText()
    assert 'the call returned after' in log and 'callback of the grab' in log
    assert not ext.modules_manager.detectors_connected  # connected for the call only
    assert len(ext.dispatcher.viewers) == 2
    ext.settings['move', 'position'] = 2.
    ext.move()
    assert not ext.modules_manager.actuators_connected
    assert 'move_actuators(' in ext.log_widget.toPlainText()


def test_blocking_grab_with_the_modules_connected(extension):
    ext, _ = extension
    select_all(ext)
    ext.settings['mode'] = 'blocking'
    ext.get_action('connect').trigger()
    assert ext.modules_manager.detectors_connected and ext.modules_manager.actuators_connected
    ext.grab()
    assert ext.modules_manager.detectors_connected  # left as the user chose
    ext.get_action('connect').trigger()
    assert not ext.modules_manager.detectors_connected


def test_computation_in_the_callback_freezes_the_gui_but_a_blocking_call_does_not(extension, qtbot):
    ext, _ = extension
    select_all(ext)
    ext.settings['mode'] = 'blocking'
    qtbot.wait(200)  # let the heartbeat run
    ext.reset_gap()
    ext.grab()
    blocking_gap = ext._max_gap_ms
    ext.reset_gap()
    ext.settings['mode'] = ASYNC
    ext.settings['grab', 'callback_work'] = 0.5
    ext.grab()
    qtbot.waitUntil(lambda: not ext._busy, timeout=15000)
    qtbot.wait(100)
    assert blocking_gap < 400  # the event loop of grab_data keeps the heartbeat alive
    assert ext._max_gap_ms >= 450  # the sleep in the callback (GUI thread) stops it


def test_computation_in_a_worker_thread_keeps_the_gui_alive(extension, qtbot):
    ext, _ = extension
    select_all(ext)
    ext.settings['mode'] = ASYNC
    ext.settings['grab', 'callback_work'] = 0.5
    ext.settings['grab', 'work_in'] = 'in a worker thread'
    qtbot.wait(200)
    ext.reset_gap()
    ext.grab()
    qtbot.waitUntil(lambda: 'worker thread done' in ext.log_widget.toPlainText(), timeout=15000)
    assert ext._max_gap_ms < 400  # the sleep of the worker does not stop the heartbeat


def test_a_blocking_call_is_nested_but_a_callback_is_not(extension, qtbot):
    ext, _ = extension
    select_all(ext)
    ext.settings['mode'] = 'blocking'
    QtCore.QTimer.singleShot(20, ext.move)  # a click during the wait of the blocking grab
    ext.grab()
    assert 'move called at depth 2' in ext.log_widget.toPlainText()
    assert ext._depth == 0

    ext.log_widget.clear()
    ext.settings['mode'] = ASYNC
    QtCore.QTimer.singleShot(20, ext.move)
    ext.grab()  # returns at once
    qtbot.wait(300)
    assert 'depth' not in ext.log_widget.toPlainText()


def test_slows_the_mock_detectors(extension):
    ext, _ = extension
    select_all(ext)
    ext.settings['grab', 'slow_ms'] = 700
    detector = ext.modules_manager.get_mod_from_name('Det0D')
    assert detector.settings.child('detector_settings', 'wait_time').value() == 700
    assert 'wait time set to 700 ms' in ext.log_widget.toPlainText()


def test_live_stops(extension, qtbot):
    ext, _ = extension
    select_all(ext)
    ext.settings['grab', 'live_interval'] = 0
    ext.get_action('live').trigger()
    qtbot.waitUntil(lambda: ext.log_widget.toPlainText().count('callback of the grab') >= 2, timeout=15000)
    ext.get_action('live').trigger()
    qtbot.waitUntil(lambda: not ext._busy, timeout=15000)
    assert 'live stopped' in ext.log_widget.toPlainText()


def test_quit(extension):
    ext, _ = extension
    assert ext._quit_fun() is True


def test_the_experiment_file_describes_the_modules_of_the_extension():
    """``resources/optional_experiments/modules_manager_explorer.xml`` has what the extension explores"""
    from pathlib import Path
    from xml.etree import ElementTree

    import pymodaq_plugins_mockexamples as package

    root = ElementTree.parse(Path(package.__file__).parent / 'resources' / 'optional_experiments'
                             / 'modules_manager_explorer.xml').getroot()
    names = {element.text for element in root.iter('name')}
    assert names == {'Xaxis', 'Yaxis', 'Det0D', 'Det1D', 'Det2D'}


def test_the_optional_experiment_is_not_copied_automatically(monkeypatch, tmp_path):
    """The user copies it if wanted: ``copy_experiments`` only copies the files at the root of ``resources``"""
    import pymodaq_plugins_mockexamples as package
    from pymodaq_plugins_mockexamples import utils

    monkeypatch.setattr('pymodaq.utils.config.get_set_experiment_path', lambda user=False: tmp_path)
    utils.copy_experiments(package.config)
    assert not (tmp_path / 'modules_manager_explorer.xml').exists()


HELP_FILE = modules_manager_explorer.__file__.replace('.py', '.help.md')


def test_the_help_file_follows_the_convention_of_the_extensions():
    """``<module>.help.md`` next to the module: title, intro ending with the marker, link to the full documentation"""
    from pathlib import Path

    text = Path(HELP_FILE).read_text(encoding='utf-8')
    assert text.startswith('# Modules Manager Explorer')
    assert '<!-- end of intro -->' in text
    assert '## Full documentation' in text


def test_the_help_is_found_by_pymodaq():
    from pymodaq_utils.help import get_help_text

    text = get_help_text(ModulesManagerExplorer)
    if text is None:
        pytest.skip('The released PyMoDAQ only looks for help.md; <module>.help.md is read from the next version')
    assert text.startswith('# Modules Manager Explorer')
