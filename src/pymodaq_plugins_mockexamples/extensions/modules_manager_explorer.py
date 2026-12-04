"""Teaching extension: explore the ``ModulesManager`` and the difference between asynchronous and blocking calls.

Load the experiment ``modules_manager_explorer`` (two actuators and three detectors, the *Mock* instruments of PyMoDAQ;
the file is in ``resources/optional_experiments``, to copy in your experiments folder if you want it), open the extension, then select the modules in the list
at the top left (``self.modules_manager.settings_tree``), then use the toolbar. The extension shows:

* how to list and select the modules, and how the manager tells about it (``detectors_changed``, ``actuators_changed``,
  ``det_done_signal``, ``move_done_signal`` and ``timeout_signal`` are written in the log)
* how to connect and disconnect the modules to the manager (``connect_detectors``, ``connect_actuators``)
* how to move the selected actuators and grab the selected detectors, either asynchronously (``move_actuators_with_callback``
  and ``grab_data_with_callback``: the call returns at once, the data come in a callback) or blocking
  (``move_actuators`` and ``grab_data``: the call waits, running a Qt event loop, and returns the data)
* how to display the data received in a callback with a ``ViewerDispatcher``
* what the two ways of calling really change: neither freezes the interface by itself (a blocking call runs a Qt event
  loop while it waits), but a blocking call is *nested*: a click made during the wait is handled inside the call, which
  has not returned yet (the log tells the depth of the calls). With the callbacks the call returns at once, the depth
  stays 1 and calls can be chained (move, then grab) without waiting
* what really freezes the interface: a long computation in the GUI thread, in a callback as well as after a blocking call.
  The *heartbeat* (a QTimer every 20 ms) records the longest silence of the interface; run the computation in a worker
  thread (setting *Computation runs*) to see it stay alive

This is a demonstration, not a model: the blocking calls and the ``time.sleep`` option are there to be observed. Extensions
of a real experiment should use the callbacks and never sleep (see ``move_and_grab.py`` for the reference extension).
"""
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from qtpy import QtCore, QtWidgets

from pymodaq_gui import utils as gutils
from pymodaq_gui.plotting.data_viewers import ViewerDispatcher
from pymodaq_utils.logger import set_logger, get_module_name

from pymodaq_data import DataToExport

from pymodaq.control_modules.enums import MoveType
from pymodaq.utils.custom_ext import CustomExt
from pymodaq.utils.data import DataActuator
from pymodaq.utils.managers.modules import ModuleType

logger = set_logger(get_module_name(__file__))

EXTENSION_NAME = 'Modules Manager Explorer'
CLASS_NAME = 'ModulesManagerExplorer'

HEARTBEAT_MS = 20
EXPERIMENT_FILE = Path(__file__).parents[1] / 'resources' / 'optional_experiments' / 'modules_manager_explorer.xml'


class ModulesManagerExplorer(CustomExt):

    work_done = QtCore.Signal(float)  # emitted from the worker thread, received in the GUI thread

    params = [
        {'title': 'Mode:', 'name': 'mode', 'type': 'list', 'limits': ['asynchronous (callback)', 'blocking'],
         'value': 'asynchronous (callback)',
         'tip': 'Asynchronous: the call returns at once, the data come in a callback. '
                'Blocking: the call waits (processing Qt events) and returns the data.'},
        {'title': 'Move', 'name': 'move', 'type': 'group', 'children': [
            {'title': 'Position:', 'name': 'position', 'type': 'float', 'value': 1.0,
             'tip': 'The same target for each selected actuator (in the units of each actuator)'},
            {'title': 'Move type:', 'name': 'move_type', 'type': 'list', 'limits': ['abs', 'rel'], 'value': 'abs'},
        ]},
        {'title': 'Grab', 'name': 'grab', 'type': 'group', 'children': [
            {'title': 'Naverage:', 'name': 'naverage', 'type': 'int', 'value': 1, 'min': 1},
            {'title': 'Live interval (ms):', 'name': 'live_interval', 'type': 'int', 'value': 200, 'min': 0},
            {'title': 'Slow the Mock detectors, wait time (ms):', 'name': 'slow_ms', 'type': 'int', 'value': 100,
             'min': 0,
             'tip': "Sets the 'Wait time' of the selected detectors that have one (the Mock ones): the longer the "
                    "grab, the easier it is to click something while the extension waits"},
            {'title': 'Computation after each grab (s):', 'name': 'callback_work', 'type': 'float', 'value': 0.0,
             'min': 0.,
             'tip': 'Stands for the analysis of the data (a time.sleep here)'},
            {'title': 'Computation runs:', 'name': 'work_in', 'type': 'list',
             'limits': ['in the callback (GUI thread)', 'in a worker thread'], 'value': 'in the callback (GUI thread)',
             'tip': 'The callback runs in the GUI thread: a long computation there freezes the interface, whatever '
                    'the mode. Only a worker thread keeps the interface alive.'},
        ]},
    ]

    def __init__(self, parent: gutils.DockArea, dashboard):
        super().__init__(parent, dashboard, add_toolbar_break=False)

        self._connected = False
        self._busy = False
        self._depth = 0  # number of calls of this extension running inside each other
        self._last_tick = time.perf_counter()
        self._max_gap_ms = 0.
        self._heartbeat_count = 0

        self.setup_ui()

        # the manager signals are always listened to, so that the log shows what the manager tells
        mm = self.modules_manager
        mm.detectors_changed.connect(self._on_detectors_changed)
        mm.actuators_changed.connect(self._on_actuators_changed)
        mm.det_done_signal.connect(lambda dte: self.log(f'signal det_done_signal: {dte.get_origins()}'))
        mm.move_done_signal.connect(lambda dte: self.log(f'signal move_done_signal: {dte.get_origins()}'))
        mm.timeout_signal.connect(lambda titles: self.log(f'signal timeout_signal: no answer from {titles}'))

        self.work_done.connect(self._on_work_done)
        self._work_connected = True

        self.heartbeat = QtCore.QTimer()
        self.heartbeat.timeout.connect(self._tick)
        self.heartbeat.start(HEARTBEAT_MS)

        self.log('Select modules in the Detectors and Actuators lists, then use the toolbar (Connect, Move, Grab, Live) '
                 'and choose the mode (asynchronous or blocking) in the settings.')
        self.log('An experiment with Mock instruments to try this extension is provided but not installed '
                 f'automatically: copy {EXPERIMENT_FILE} in your PyMoDAQ experiments folder (.pymodaq/experiments), '
                 'then load it in the Dashboard.')

    # ---------------------------------------------------------------- UI
    def setup_docks_and_widgets(self):
        self.docks['modules'] = gutils.Dock('Modules (modules_manager.settings_tree)', size=(300, 400))
        self.dockarea.addDock(self.docks['modules'])
        self.docks['modules'].addWidget(self.modules_manager.settings_tree)

        self.docks['settings'] = gutils.Dock('Settings', size=(300, 200))
        self.dockarea.addDock(self.docks['settings'], 'bottom', self.docks['modules'])
        self.docks['settings'].addWidget(self.settings_tree)

        # the dispatcher creates one viewer per data received, in docks of the extension's dockarea
        self.dispatcher = ViewerDispatcher(self.dockarea, title='Received data', direction='right')

        self.docks['log'] = gutils.Dock('Log and heartbeat', size=(600, 200))
        self.dockarea.addDock(self.docks['log'], 'bottom')
        widget = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout()
        widget.setLayout(layout)
        self.heartbeat_label = QtWidgets.QLabel('heartbeat: -')
        self.heartbeat_bar = QtWidgets.QProgressBar()
        self.heartbeat_bar.setRange(0, 100)
        self.log_widget = QtWidgets.QPlainTextEdit()
        self.log_widget.setReadOnly(True)
        layout.addWidget(self.heartbeat_label)
        layout.addWidget(self.heartbeat_bar)
        layout.addWidget(self.log_widget)
        self.docks['log'].addWidget(widget)

    def setup_menus_and_toolbars(self, menubar: QtWidgets.QMenuBar = None):
        self.create_dashboard_toolbar(add_break=False)

    def setup_actions(self):
        self.add_action('connect', 'Connect', 'link', 'Connect the selected modules to the manager '
                        '(needed by the blocking calls)', checkable=True)
        self.add_action('move', 'Move', 'play_arrow', 'Move the selected actuators')
        self.add_action('grab', 'Grab', 'camera', 'Snap with the selected detectors')
        self.add_action('live', 'Live', 'autorenew', 'Grab again and again', checkable=True)
        self.add_action('reset_gap', 'Reset heartbeat', 'refresh', 'Reset the longest silence of the GUI')

    def connect_things(self):
        self.connect_action('connect', self.connect_modules)
        self.connect_action('move', self.move)
        self.connect_action('grab', self.grab)
        self.connect_action('live', self.live)
        self.connect_action('reset_gap', self.reset_gap)

    # ---------------------------------------------------------------- helpers
    @property
    def asynchronous(self) -> bool:
        return self.settings['mode'].startswith('asynchronous')

    def log(self, message: str):
        stamp = time.strftime('%H:%M:%S') + f'.{int(time.time() * 1000) % 1000:03d}'
        self.log_widget.appendPlainText(f'{stamp}  {message}')

    def _tick(self):
        now = time.perf_counter()
        gap_ms = (now - self._last_tick) * 1000
        self._last_tick = now
        self._max_gap_ms = max(self._max_gap_ms, gap_ms)
        self._heartbeat_count += 1
        self.heartbeat_bar.setValue(self._heartbeat_count % 100)
        self.heartbeat_label.setText(f'heartbeat every {HEARTBEAT_MS} ms, longest silence of the GUI: '
                                     f'{self._max_gap_ms:.0f} ms')

    def reset_gap(self):
        self._max_gap_ms = 0.

    def _on_detectors_changed(self, names: list):
        self.log(f'signal detectors_changed: {names}')
        if self._connected:
            self.log('  warning: the selection changed while connected; modules that are not selected anymore '
                     'stay connected (disconnect before changing the selection)')

    def _on_actuators_changed(self, names: list):
        self.log(f'signal actuators_changed: {names}')
        if self._connected:
            self.log('  warning: the selection changed while connected; modules that are not selected anymore '
                     'stay connected (disconnect before changing the selection)')

    def do_things_after_experiment_set(self, experiment_name: str, show_dashboard: bool = None):
        # the base class refills the manager: the selection is now empty
        super().do_things_after_experiment_set(experiment_name, show_dashboard)
        self._connected = False
        if self.has_action('connect'):
            self.get_action('connect').setChecked(False)
        self.log(f'new experiment {experiment_name!r}: detectors {self.modules_manager.detectors_name}, '
                 f'actuators {self.modules_manager.actuators_name}; the selection is empty')

    @contextmanager
    def _nested(self, name: str):
        """Count the calls of the extension running inside each other and tell when it happens

        A blocking call (``grab_data``, ``move_actuators``) runs a Qt event loop while it waits: a click made during
        the wait is handled *inside* that call, which is still waiting. With the callbacks, the calls return at once and
        the depth stays 1.
        """
        self._depth += 1
        if self._depth > 1:
            self.log(f'{name} called at depth {self._depth}: this click was handled inside the event loop of a '
                     f'blocking call, which has not returned yet')
        try:
            yield
        finally:
            self._depth -= 1

    def value_changed(self, param):
        if param.name() == 'slow_ms':
            changed = []
            for det in self.modules_manager.detectors:
                try:
                    det.settings.child('detector_settings', 'wait_time').setValue(param.value())
                    changed.append(det.title)
                except (KeyError, AttributeError):
                    pass
            self.log(f"wait time set to {param.value()} ms for {changed or 'no selected detector (none has one)'}")

    # ---------------------------------------------------------------- connect
    def connect_modules(self):
        connect = self.is_action_checked('connect')
        self.modules_manager.connect_detectors(connect)
        self.modules_manager.connect_actuators(connect)
        self._connected = connect
        self.log(f'{"connect" if connect else "disconnect"}: detectors '
                 f'{self.modules_manager.selected_detectors_name}, actuators '
                 f'{self.modules_manager.selected_actuators_name}')

    # ---------------------------------------------------------------- move
    def move(self):
        with self._nested('move'):
            self._move()

    def _move(self):
        names = self.modules_manager.selected_actuators_name
        if not names:
            self.log('no actuator selected (check some in the Actuators list)')
            return
        # the target has units: those of each actuator, so that no conversion is needed
        dte = DataToExport('targets', data=[
            DataActuator(name, data=self.settings['move', 'position'],
                         units=self.modules_manager.get_mod_from_name(name, ModuleType.Actuator).units)
            for name in names])
        mode = MoveType(self.settings['move', 'move_type'])
        if self.asynchronous:
            self.log(f'move_actuators_with_callback({names}) ...')
            self.modules_manager.move_actuators_with_callback(dte, mode=mode, callback=self._on_move_done)
            self.log("... the call returned: the move is probably not finished")
        else:
            if not self._connected:
                self.modules_manager.connect_actuators()  # temporary, as the optimizers do
            self.log(f'move_actuators({names}) (blocking) ...')
            t0 = time.perf_counter()
            dte_reached = self.modules_manager.move_actuators(dte, mode=mode)
            self.log(f"... the call returned after {1000 * (time.perf_counter() - t0):.0f} ms, "
                     f"positions: {[(d.name, d.value()) for d in dte_reached]}")
            if not self._connected:
                self.modules_manager.connect_actuators(False)

    def _on_move_done(self, dte: DataToExport):
        self.log(f'callback of the move: {[(d.origin, d.value()) for d in dte]}')

    # ---------------------------------------------------------------- grab
    def grab(self):
        with self._nested('grab'):
            self._grab()

    def _grab(self):
        names = self.modules_manager.selected_detectors_name
        if not names:
            self.log('no detector selected (check some in the Detectors list)')
            return
        if self._busy:
            self.log('a grab is already running (the blocking call lets the GUI process this click: '
                     're-entrance!)')
            return
        n_avg = self.settings['grab', 'naverage']
        self._busy = True
        if self.asynchronous:
            self.log(f'grab_data_with_callback({names}) ...')
            self.modules_manager.grab_data_with_callback(Naverage=n_avg, callback=self._on_grab_done)
            self.log('... the call returned: the data are not here yet')
        else:
            if not self._connected:
                self.modules_manager.connect_detectors()
            self.log(f'grab_data({names}) (blocking) ...')
            t0 = time.perf_counter()
            dte = self.modules_manager.grab_data(Naverage=n_avg)
            self.log(f'... the call returned after {1000 * (time.perf_counter() - t0):.0f} ms with the data')
            if not self._connected:
                self.modules_manager.connect_detectors(False)
            self._on_grab_done(dte)

    def _on_grab_done(self, dte: DataToExport):
        self.log(f'callback of the grab: {dte.get_full_names()}')
        if len(dte) > 0:
            self.dispatcher.show_data(dte)
        else:
            self.log('  empty data: timeout (is the manager connected to the detectors?)')
        self._busy = False
        work = self.settings['grab', 'callback_work']
        if work > 0 and len(dte) > 0:
            if self.settings['grab', 'work_in'].startswith('in the callback'):
                self.log(f'  computation of {work} s in the GUI thread: the interface is frozen ...')
                time.sleep(work)
                self.log('  ... computation done')
            else:
                self.log(f'  computation of {work} s started in a worker thread: the interface stays alive')
                threading.Thread(target=self._compute, args=(work,), daemon=True).start()
        if self.is_action_checked('live') and self.asynchronous:
            QtCore.QTimer.singleShot(self.settings['grab', 'live_interval'], self.grab)

    def _compute(self, seconds: float):
        """Runs in a worker thread: no Qt widget here, the result goes back with a signal"""
        t0 = time.perf_counter()
        time.sleep(seconds)  # the analysis of the data
        self.work_done.emit(time.perf_counter() - t0)

    def _on_work_done(self, seconds: float):
        self.log(f'  ... computation of the worker thread done ({seconds:.1f} s)')

    def live(self):
        with self._nested('live'):
            self._live()

    def _live(self):
        if not self.is_action_checked('live'):
            self.log('live stopped')
            return
        self.log('live started')
        if self.asynchronous:
            self.grab()  # each callback programs the next grab
        else:
            # the loop of the PID and of the optimizers: simple to write but the call hides a Qt event loop
            if not self._connected:
                self.modules_manager.connect_detectors()
            try:
                while self.is_action_checked('live'):
                    dte = self.modules_manager.grab_data(Naverage=self.settings['grab', 'naverage'])
                    self._on_grab_done(dte)
                    loop = QtCore.QEventLoop()
                    QtCore.QTimer.singleShot(self.settings['grab', 'live_interval'], loop.quit)
                    loop.exec()
            finally:
                if not self._connected:
                    self.modules_manager.connect_detectors(False)

    def _quit_fun(self) -> bool:
        self.heartbeat.stop()
        if self._work_connected:
            self.work_done.disconnect(self._on_work_done)
            self._work_connected = False
        if self.has_action('live'):
            self.get_action('live').setChecked(False)
        if self._connected:
            self.modules_manager.connect_detectors(False)
            self.modules_manager.connect_actuators(False)
        self.dispatcher.close()
        return True


def main():
    """Run the extension on its own: loads a Dashboard (hidden), then the extension"""
    import sys
    from pymodaq_gui.qt_utils import mkQApp
    from pymodaq.dashboard import load_dashboard_with_arguments
    from pymodaq.utils.gui_utils.loader_utils import create_extension

    app = mkQApp('Modules Manager Explorer')
    win, dashboard, _ = load_dashboard_with_arguments(show_dashboard=False, load_extension=False)
    win.mainwindow.setVisible(False)
    win_ext, ext = create_extension(dashboard, ModulesManagerExplorer, show_extension=True)
    sys.exit(app.exec())


if __name__ == '__main__':
    main()
