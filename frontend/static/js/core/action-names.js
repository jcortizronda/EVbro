/* EVbro — The closed list of what the page's markup may call.
 *
 * A `data-on-click="name(…)"` (or `data-on-change`, `data-on-input`, `data-on-enter`) only runs when `name` is on this list:
 * core/actions.js, loaded right after this file, refuses anything else, says so once in the console and does nothing. So a text
 * that slipped into the page unescaped cannot use an attribute to call a function of the browser, of a library (Leaflet's `L.*`)
 * or one of the app's that no button was ever meant to reach (security audit of 27-11-2026, B12).
 *
 * ADDING A HANDLER: write its name here, under the script that defines it (a new script gets a new line). That is all.
 *   - a global function: 'saveExpense'            - a method of an object the script puts on `window`: 'Dock.move'
 *   - the name is compared as a whole text: 'Dock.move' does not allow `Dock.reset`, nor `window.Dock.move`.
 * tests/test_action_names.py fails when a handler used in the templates or in the JavaScript is missing here (it prints the line
 * to add), and when a name here is used by nothing or is not a function the app defines: every name on this list is one more
 * thing an injected attribute could call, so nothing goes in «just in case».
 *
 * (Classic script: it only sets `window.EbroActionNames`; core/actions.js takes its own copy when it loads.)
 */
window.EbroActionNames = Object.freeze([
  // core/i18n.js
  'I18n.setLanguage',
  // core/auth.js
  'EbroAuth.closeEmailModal', 'EbroAuth.closePasswordModal', 'EbroAuth.logout', 'EbroAuth.openEmailModal',
  'EbroAuth.openPasswordModal',
  // core/feedback.js
  'appDialogAnswer', 'closeActionSheet',
  // core/actions.js
  'removeClosest',
  // core/pwa.js
  'installPWA',
  // core/navigation.js
  'switchSettingsSubTab', 'switchTab', 'toggleNativeAccordion', 'viewChargeDetails',
  // core/vehicles.js
  'onVehicleChange', 'retryRead', 'selectVehicle', 'triggerVehicleDiscovery',
  // core/telemetry.js
  'onClimateSliderInput',
  // core/commands.js
  'closePinModal', 'executeCommandDirect', 'executePendingCommand', 'locateGps', 'openSunroofActionSheet', 'openTrunkActionSheet',
  'openUpdatePinModal', 'openWindowsActionSheet', 'promptCommand', 'climateOnAtSetpoint', 'toggleLockState',
  // features/drives.js
  'closeEditDriveModal', 'closeRouteModal', 'deleteDrive', 'loadDrives', 'loadMoreDrives', 'openEditDriveModal', 'openRouteModal',
  'saveEditedDrive', 'seekRouteReplay', 'toggleRouteReplay',
  // features/journeys.js
  'Journeys.close', 'Journeys.open', 'Journeys.openForm', 'Journeys.remove', 'Journeys.save', 'Journeys.schedulePreview',
  // features/maintenance.js
  'addSuggestedTask', 'closeCompleteMaintModal', 'closeItemMaintModal', 'closeItvModal', 'closeMaintEventModal', 'deleteMaintItem',
  'deleteMaintenanceLog', 'openCompleteMaintModal', 'pickEventIdea', 'saveMaintItem', 'setMaintenanceMode',
  'showAddMaintenanceModal', 'showEditMaintenanceModal', 'showItvModal', 'showMaintEventModal', 'submitCompleteMaint', 'submitItv',
  'submitMaintEvent',
  // features/maintenance-official.js
  'closeRegisterOfficialRevisionModal', 'onRevisionIntervalSelectChange', 'showRegisterOfficialRevisionModal',
  'submitOfficialRevision',
  // features/maintenance-advice.js
  'MaintAdvice.check', 'MaintAdvice.enable', 'MaintAdvice.later', 'MaintAdvice.log', 'MaintAdvice.more',
  // features/maintenance-invoices.js
  'closeInvoiceViewerModal', 'deleteMaintenanceInvoice', 'handleDirectInvoiceSelected', 'openInvoiceViewer',
  'triggerAttachInvoice',
  // features/charge-sessions.js
  'closeChargeCostModal', 'editChargeMeter', 'loadCharges', 'loadMoreCharges', 'onChargeSessionChanged', 'openChargeCostModal',
  'saveChargeCost', 'setChargeType',
  // features/charge-manual.js
  'ManualCharges.close', 'ManualCharges.open', 'ManualCharges.placeChanged', 'ManualCharges.remove', 'ManualCharges.save',
  // features/data-import.js
  'DataImport.back', 'DataImport.close', 'DataImport.fileChosen', 'DataImport.open', 'DataImport.pickFile', 'DataImport.remap',
  'DataImport.run', 'DataImport.undo',
  // features/geofences.js
  'centerGeofenceOnCar', 'centerGeofenceOnUserLocation', 'closeGeofenceModal', 'deleteGeofence', 'onGeofenceCostModeChange',
  'onGeofenceRadiusSlider', 'openCreateGeofenceModal', 'openEditGeofenceModal', 'searchGeofenceLocation', 'submitGeofenceModal',
  'toggleGeofenceChargingOptions', 'zoomToGeofenceOnOverviewMap',
  // features/account.js
  'EbroReset.move', 'EbroReset.newCaptcha', 'EbroReset.release', 'EbroReset.resend', 'EbroReset.submit', 'EbroReset.toggleShow',
  'MqttHa.remove', 'MqttHa.save', 'MqttHa.test', 'accountFormChanged', 'closeAccountModal', 'closeEbroPasswordModal',
  'closeEbroPinModal', 'closeEbroResetModal', 'openAccountModal', 'openEbroPasswordModal', 'openEbroPinModal',
  'openEbroResetModal', 'setPinPolicy', 'submitEbroLogin', 'submitEbroPassword', 'submitEbroPin', 'toggleEbroPassword',
  'toggleEbroPasswordFields', 'toggleEbroPinFields',
  // features/notifications.js
  'clearNotificationLogs', 'closeNotificationsModal', 'enableNotificationsHere', 'openNotificationSettings',
  'openNotificationsModal', 'saveNotificationConfig', 'testNotificationChannel',
  // features/theme.js
  'setAccent', 'setThemeMode',
  // features/polling.js
  'pollCurrentVehicle',
  // features/sensors.js
  'filterSensorsList', 'refreshSensorsList', 'showSensorsTechnical',
  // features/car-channel.js
  'reconnectCarChannel',
  // features/vehicle-profile.js
  'foldVehicleSections', 'openVehicleSettings', 'saveVehicleProfile',
  // features/loan.js
  'Loan.autoPayment', 'Loan.back', 'Loan.close', 'Loan.feePreview', 'Loan.open', 'Loan.owedOn', 'Loan.preview', 'Loan.remove', 'Loan.saveRepay', 'Loan.saveTerms',
  'Loan.showRepay', 'Loan.showTerms',
  // features/accounts.js
  'closeManualVehicleModal', 'closeMemberModal', 'deleteCurrentVehicle', 'manOnBrandChange', 'manOnModelChange', 'openManualVehicleModal',
  'openMemberModal', 'removeMember', 'resetMemberPassword', 'saveManualVehicle', 'saveMember', 'setMemberLevel',
  'toggleMemberActive',
  // features/parts.js
  'addPickerRow', 'applyCatalogEntry', 'closePartModal', 'deletePart', 'onPartCategoryChange', 'openPartModal', 'proposePart',
  'renderParts', 'savePart', 'setVehiclePane', 'togglePartsCatalog', 'useCatalogEntry',
  // features/vehicle-documents.js
  'pickVehicleDocument',
  // features/expenses.js
  'closeExpenseModal', 'deleteExpense', 'openExpenseModal', 'saveExpense', 'setExpenseCat',
  // features/refuels.js
  'closeRefuelModal', 'deleteRefuel', 'openRefuelModal', 'saveRefuel',
  // features/fuel-stations.js
  'FuelStations.nearCar', 'FuelStations.searchHere', 'FuelStations.toggleBig', 'FuelStations.toggleFuel', 'FuelDiscounts.open', 'FuelDiscounts.close', 'FuelDiscounts.add',
  // features/charge-stations.js
  'ChargeStations.nearCar', 'ChargeStations.searchHere', 'ChargeStations.toggleBig', 'ChargeStations.setKind',
  // features/fuses.js
  'Fuses.close', 'Fuses.open', 'Fuses.search', 'Fuses.setView',
  // features/obd.js
  'Obd.cancelPicker', 'Obd.connect', 'Obd.copyLog', 'Obd.disconnect', 'Obd.downloadLog', 'Obd.openPicker', 'Obd.readOnce', 'Obd.resetLayout',
  'Obd.savePicker', 'Obd.toggleLive',
  // features/timeline.js
  'clearTimelineSearch', 'loadTimeline', 'onTimelineSearchInput', 'openTimelineItem', 'setTimelineKind',
  // features/comfort.js
  'comfortPreset', 'onClimateSliderChange', 'toggleComfort',
  // features/climate-schedule.js
  'ClimateSchedule.add', 'ClimateSchedule.remove', 'ClimateSchedule.toggle', 'ClimateSchedule.toggleDay',
  'ClimateSchedule.pick', 'ClimateSchedule.updateTempLabel',
  'News.open', 'News.dismiss',
  'YearReview.open', 'YearReview.openFromBanner', 'YearReview.close', 'YearReview.dismiss', 'YearReview.pick', 'YearReview.share',
  // features/review-share.js
  'ReviewShare.close', 'ReviewShare.save', 'ReviewShare.share',
  // features/month-review.js
  'MonthReview.open', 'MonthReview.openFromBanner', 'MonthReview.close', 'MonthReview.dismiss', 'MonthReview.step', 'MonthReview.share',
  // features/car-timers.js
  'CarTimers.open', 'CarTimers.close', 'CarTimers.save', 'CarTimers.cancel', 'CarTimers.pickTime',
  'SharePosition.open', 'SharePosition.close', 'SharePosition.create', 'SharePosition.copy', 'SharePosition.send', 'SharePosition.cut',
  // features/accident-report.js
  'AccidentReport.start', 'AccidentReport.open', 'AccidentReport.close', 'AccidentReport.remove', 'AccidentReport.next', 'AccidentReport.back',
  'AccidentReport.invite', 'AccidentReport.takeOver', 'AccidentReport.fillHere', 'AccidentReport.copyLink', 'AccidentReport.sendLink',
  'AccidentReport.undoSketch', 'AccidentReport.clearSketch', 'AccidentReport.pickPhotos', 'AccidentReport.addPhotos', 'AccidentReport.deletePhoto',
  'AccidentReport.toSigning', 'AccidentReport.backToEdit', 'AccidentReport.clearSign', 'AccidentReport.sign', 'AccidentReport.sharePdf',
  'AccidentReport.viewDone', 'AccidentReport.viewDraft', 'AccidentReport.viewSigned',
  // features/departure.js
  'Departure.save', 'Departure.setEnabled', 'Departure.setTime', 'Departure.toggleDay',
  // features/traccar.js
  'Traccar.onCredentialsChange', 'Traccar.pickCar', 'Traccar.remove', 'Traccar.save', 'Traccar.test',
  // features/account-data.js
  'AccountData.closeDelete', 'AccountData.download', 'AccountData.importFile', 'AccountData.openDelete', 'AccountData.pick',
  // features/car-book.js
  'CarBook.all', 'CarBook.close', 'CarBook.download', 'CarBook.open',
  // features/charge-control.js
  'ChargeControl.clearSchedule', 'ChargeControl.start', 'ChargeControl.stop',
  // features/home-widgets.js
  'ComfortWidgets.add', 'ComfortWidgets.move', 'ComfortWidgets.openAdd', 'ComfortWidgets.remove', 'ComfortWidgets.reset',
  'ComfortWidgets.startEditing', 'ComfortWidgets.stopEditing', 'EnergyWidgets.add', 'EnergyWidgets.move', 'EnergyWidgets.openAdd',
  'EnergyWidgets.remove', 'EnergyWidgets.reset', 'EnergyWidgets.startEditing', 'EnergyWidgets.stopEditing', 'HomeWidgets.add',
  'HomeWidgets.move', 'HomeWidgets.openAdd', 'HomeWidgets.remove', 'HomeWidgets.reset', 'HomeWidgets.startEditing',
  'HomeWidgets.stopEditing', 'WidgetBoards.closeAdd',
  // features/dock.js
  'Dock.add', 'Dock.close', 'Dock.move', 'Dock.open', 'Dock.remove', 'Dock.reset',
  // features/account-access.js
  'AccountAccess.close', 'AccountAccess.open',
  // features/account.js (MQTT form: the warning when TLS is off)
  'MqttHa.checkTls',
  // features/legal-notice.js
  'LegalNotice.acknowledge', 'LegalNotice.closeNotice', 'LegalNotice.downloadMine',
  // features/drives.js: close a trip left open (29-11-2026)
  'closeOpenDrive',
  // features/account-zone.js
  'AccountZone.choose', 'AccountZone.useBrowser',
  'setPrivateIds',
  // (a script that brings new handlers adds its line above this one)
]);
