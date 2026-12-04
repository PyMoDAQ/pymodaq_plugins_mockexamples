# Modules Manager Explorer

A teaching extension to explore the `modules_manager` of an extension: select the actuators and detectors of the
Dashboard, move and grab them, and compare asynchronous calls (with a callback) with blocking calls. The data received
are displayed with a `ViewerDispatcher` and the signals of the manager are written in a log.

## Typical workflow

1. Define an experiment in the [Dashboard](https://pymodaq.cnrs.fr/en/latest/modules/DashBoard.html) and apply it with the
   Dashboard toolbar of the extension. An experiment with *Mock* instruments (two actuators, three detectors) is provided
   in `resources/optional_experiments/modules_manager_explorer.xml` of `pymodaq_plugins_mockexamples`: it is not copied
   automatically, copy it in your `.pymodaq/experiments` folder to load it.
2. Check actuators and detectors in the lists at the top left (the `settings_tree` of the manager): the log shows
   `detectors_changed` and `actuators_changed`.
3. Choose the **Mode** in the settings: *asynchronous (callback)* or *blocking*.
4. Press **Move** (all the selected actuators go to the same *Position*), **Grab** (one snap of the selected
   detectors, shown in the viewers) or **Live** (grab again and again). **Connect** connects the selected modules to the
   manager: the blocking calls need it, and connect temporarily when it is not checked.
5. Read the log: in asynchronous mode the call returns at once and the data arrive in the callback, in blocking mode the
   call returns after the data.

## Good to know

- Neither way of calling freezes the interface by itself: a blocking call runs a Qt event loop while it waits. The
  difference is that a blocking call is *nested*. Slow the Mock detectors (*wait time* of 2000 ms), press **Grab** in
  *blocking* mode, then press **Move** during the wait: the log says `move called at depth 2`, handled inside the grab
  that has not returned. In *asynchronous* mode the calls return at once and the depth stays 1.
- What freezes the interface is a long computation in the GUI thread, in a callback as well as after a blocking call:
  set *Computation after each grab* and watch the longest silence of the *heartbeat*. Choose *in a worker thread* to
  see the interface stay alive: a callback keeps the GUI thread free only if the heavy work leaves it.
- Change the selection while the modules are connected: the modules that are not selected anymore stay connected
  (disconnect before changing the selection).
- After a new experiment is applied the selection is empty.
- This is a demonstration: do not copy its blocking calls nor its `time.sleep` in the extension of a real experiment,
  take *Move and Grab* of the same package as a model.

<!-- end of intro -->

## Full documentation

See the [Modules Manager page](https://pymodaq.cnrs.fr/en/latest/developer_folder/managers.html#modules-manager) of the
developer documentation.
