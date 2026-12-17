// Keep the PCM path off the editor thread. The audio worklet transfers credit
// directly to this worker, including when large arrangements are being redrawn.
let socket, port, underruns = 0;
const startup = [];

function send(command) {
  if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(command));
}

function deliver(buffer) {
  if (port) port.postMessage(buffer, [buffer]);
  else startup.push(buffer);  // Bounded by the initial window, no credit until attached.
}

self.onmessage = ({data}) => {
  if (data.setup) {
    socket = new WebSocket("ws://" + location.host + "/api/studio/realtime");
    socket.binaryType = "arraybuffer";
    socket.onopen = () => {
      socket.send(data.token);
      send(data.setup);
    };
    socket.onmessage = ({data}) => {
      if (data instanceof ArrayBuffer) return deliver(data);
      const event = JSON.parse(data);
      if (event.type === "status") event.underruns += underruns;
      self.postMessage(event);
    };
    socket.onclose = () => self.postMessage({type:"error",detail:"Real-time session ended. Reconnect to resume."});
  } else if (data.port) {
    port = data.port;
    port.onmessage = ({data}) => {
      underruns = data.underruns;
      send({action:"consumed",blocks:data.blocks});
    };
    for (const buffer of startup) deliver(buffer);
    startup.length = 0;
  } else send(data);
};
