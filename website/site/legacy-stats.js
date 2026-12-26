const params = new URLSearchParams(location.hash.slice(1));
params.delete('tab');
location.replace('./#tab=stats' + (params.size ? '&' + params : ''));
