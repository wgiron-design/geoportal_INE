import { proxyToBackend } from "../../deploy/pages/proxy.js";

export const onRequest = (context) => proxyToBackend(context);
