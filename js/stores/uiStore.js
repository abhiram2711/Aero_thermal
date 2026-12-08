/**
 * UI State Store (filters, toggles, selection, display preferences).
 */
export class UIStore {
  constructor() {
    this.listeners = new Set();
    this.state = {
      selectedDetectionId: null,
      severityFilter: 'ALL',
      statusFilter: 'ALL',
      timeWindowMin: 0, // 0 = all
      showBoxes: true,
      showLabels: true,
      showConf: true,
      pulseEnabled: true,
      soundMuted: true,
      coordFormat: 'DD', // 'DD' | 'DMS'
      thermalPalette: 'RAINBOW', // 'RAINBOW' | 'INFERNO' | 'IRON'
      activeView: 'OVERVIEW', // 'OVERVIEW' | 'MAP' | 'ALERTS' | 'SENSORS' | 'TIMELINE' | 'ANALYTICS'
      flashOn: false,
      replaySpeed: 1,
    };
  }

  subscribe(fn) {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }

  emit() {
    for (const fn of this.listeners) fn(this.state);
  }

  set(partial) {
    Object.assign(this.state, partial);
    this.emit();
  }
}
