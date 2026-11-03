from os import getenv
from time import sleep
from json import dumps
from requests import get
from websocket import WebSocket, create_connection
from toolbox.chrome import Chrome
from toolbox.logger import logger
from toolbox.utils import Network, retry, get_receive_address
from selenium.common.exceptions import NoSuchElementException


class Eternl:
    def __init__(
            self,
            driver: Chrome,
            network: str,
            subnetwork: str,
            token_name: str,
            connect: str
    ) -> None:

        self.__extension_url: str = "chrome-extension://kmhcihpebfmpgmihbkipmjlmmioameka"
        self.__url: str = f"{self.__extension_url}/index.html#/{connect}/wallet/home"
        self.__offscreen_url: str = f"{self.__extension_url}/app/offscreen.html"
        self.__sign_tx_url: str = f"{self.__extension_url}/app/signTx.html"
        self.__receive_url: str = f"{self.__extension_url}/index.html#/{connect}/wallet/receive"
        self.__driver: Chrome = driver
        self.__network: str = network
        self.__subnetwork: str = subnetwork
        self.__token_name: str = token_name
        self.__sign_key: str = getenv('SIGN_KEY')
        self.__receive_address: str = ""
        self.__opened_tabs: list[str] = self.__driver.window_handles

        self.__driver.switch_to.window(self.__driver.get_init_tab())

        # self.open_wallet()
        # self.__set_receive_address()

        self.__set_receive_address_from_env()

    @retry()
    def __set_receive_address(self) -> None:

        logger.debug(f"Setting {self.__subnetwork} address")

        for _ in range(10):

            self.__driver.get(self.__receive_url)

            sleep(3)

            self.__driver.find_element_by_xpath(
                '/html/body/div[1]/div[2]/div[1]/div'
                '/div[2]/main/div/div/div/div/div/div[2]/div/div[1]/div/div/div[2]/div/div[2]/button'
            ).click()

            sleep(2)

            self.__receive_address = self.__driver.find_element_by_xpath(
                '/html/body/div[3]/div/div/div/div[2]/div/div[1]'
            ).text

            if len(self.__receive_address) > 0 and '.' not in self.__receive_address:

                logger.info(f"{self.__subnetwork} address: {self.__receive_address}")

                break

            logger.error(f"{self.__subnetwork} address is unknown")

            raise ValueError

        else:

            logger.critical(f"Failed to set {self.__subnetwork} address")
            raise ValueError

    def __set_receive_address_from_env(self) -> None:

        self.__receive_address = get_receive_address(self.__subnetwork)
        logger.info(f"{self.__subnetwork} address: {self.__receive_address}")

    def accept_tos(self) -> None:

        logger.debug("Finding ToS dialog")

        self.__driver.get(self.__url)
        sleep(10)

        try:

            # check if ToS dialog exist
            self.__driver.find_element_by_xpath('//*[@id="modal-accept-terms"]')
            logger.debug("ToS dialog found")

            self.__driver.find_element_by_xpath(
                '//*[@id="tos-privacy"]/input'
            ).click()

            sleep(1)

            self.__driver.find_element_by_xpath(
                '//*[@id="immediate-execution"]/input'
            ).click()

            sleep(1)

            self.__driver.find_element_by_xpath(
                '//*[@id="responsibility"]/input'
            ).click()

            sleep(1)

            self.__driver.find_element_by_xpath(
                '//*[@id="modal-accept-terms"]/div/div/div[2]/div[2]/div[3]/div[2]/button'
            ).click()

            logger.debug("ToC dialog closed")

        except Exception:
            pass

    @retry()
    def open_wallet(self) -> None:

        logger.debug(f"Opening {self.__subnetwork} wallet at {self.__url}")

        self.__driver.get(self.__url)
        sleep(10)

        for _ in range(10):

            try:

                # Checking if the page is fully loaded
                self.__driver.find_element_by_xpath(
                    '//*[@id="eternl-app"]/div[2]/div[1]/div/div[1]/div/div[2]/div/div[1]/'
                    'div/div/div/div/div/button/div/div/div/div[1]/div[2]/div[1]/div/div/div'
                )

                logger.debug(f"{self.__subnetwork} wallet url opened successfully")

                break

            except NoSuchElementException:

                logger.error(f"{self.__subnetwork} wallet is not fully loaded")
                self.__driver.refresh()
                sleep(10)
                pass

        else:

            logger.critical(f"Failed to load {self.__subnetwork} wallet")
            raise ValueError

        self.__sync_dapp_account()

    def __sync_dapp_account(self) -> None:

        # Eternl's offscreen document copies the dApp account of the selected network into chrome.storage,
        # where the background worker reads it to answer dApp connect requests. With a Chrome profile created
        # by an older Eternl version, the offscreen document fails on startup ("No account data found")
        # and stops syncing, so the bridge gets "no account set". Reloading it makes it sync again.
        logger.debug("Reloading Eternl offscreen document to sync the dApp account")

        debugger_address: str = self.__driver.capabilities["goog:chromeOptions"]["debuggerAddress"]
        targets: dict = get(f"http://{debugger_address}/json").json()

        for target in targets:

            if target.get("url", "") == self.__offscreen_url:
                break

        else:

            logger.critical("Eternl offscreen document not found")
            raise ValueError

        web_socket: WebSocket = create_connection(target["webSocketDebuggerUrl"])

        try:
            web_socket.send(dumps({
                "id": 1,
                "method": "Runtime.evaluate",
                "params": {"expression": "location.reload()"}
            }))
        finally:
            web_socket.close()

        for _ in range(30):

            sleep(1)

            # The driver is still on the Eternl wallet page, so both storages are reachable from here
            dapp_account: dict = self.__driver.execute_async_script(
                """
                const done = arguments[arguments.length - 1];
                const expected = localStorage.getItem(`dappAccountId_${localStorage.getItem('networkId')}`);
                chrome.storage.local.get('dappAccountId').then(r => done({
                    expected: expected,
                    synced: r.dappAccountId
                }));
                """
            )

            if dapp_account["expected"] and dapp_account["synced"] == dapp_account["expected"]:

                logger.debug(f"{self.__subnetwork} dApp account {dapp_account['synced']} synced successfully")

                return

        logger.critical(
            f"{self.__subnetwork} dApp account is not synced "
            f"(expected: {dapp_account['expected']}, synced: {dapp_account['synced']})"
        )
        raise ValueError

    @retry()
    def sign_and_confirm_transaction(self) -> None:

        logger.debug("Opening Sign Tx element in new Chrome tab")

        self.__driver.switch_to.new_window(type_hint="tab")
        self.__driver.get(self.__sign_tx_url)

        logger.debug("The Sign Tx element opened successfully")

        sleep(10)

        logger.debug(f"Inserting Sign Key for {self.__subnetwork} wallet")

        # Note: Using XPath by ID is not an option
        # because the same ID appears twice
        # and the one retrieved is incorrect
        self.__driver.find_element_by_xpath(
            '//*[@id="passwordInput"]'
        ).send_keys(self.__sign_key)

        logger.debug("The Sign Key inserted successfully")

        sleep(1)

        logger.debug("Start confirming transaction")

        self.__driver.find_element_by_xpath(
            '//*[@id="eternl-sign-tx"]/div/div/div[2]/div[2]/div[2]/div/div/div/div[4]/div[2]/button[2]'
        ).click()

        # wait for the transaction to be signed
        sleep(5)

        logger.debug("The transaction confirmed successfully")

        self.__driver.close()
        self.__driver.switch_to.window(self.__driver.get_init_tab())

    def get_receive_address(self) -> str:

        return self.__receive_address

    def get_subnetwork(self) -> str:

        return self.__subnetwork

    def get_web_app_identifier(self) -> str:

        return self.__subnetwork if self.__network == Network.apex else self.__network

    def get_token_name(self) -> str:

        return self.__token_name
